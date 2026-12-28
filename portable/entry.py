import os, sys, msvcrt, threading, time, traceback, subprocess, json, _thread
from pathlib import Path
from urllib.request import build_opener, ProxyHandler

home = Path(sys.executable).resolve().parents[1]
os.environ['SANGAM_HOME'] = str(home)
os.environ['SANGAM_EVIDENCE'] = 'postgres'
os.environ.pop('SANGAM_PGBIN',None)
import pg_runtime as pg
os.environ['SANGAM_STATE'] = str(pg.ROOT)
port = int(os.environ.get('SANGAM_EDGE_PORT', '8817'))
if not 1024 <= port <= 65535:
    raise ValueError('Invalid SANGAM_EDGE_PORT')
url = f'http://127.0.0.1:{port}/'
stop = Path('logs/stop.request')
children = {}
closing = False

def open_dashboard():
    """Use app-specific browser storage, leaving the user's normal profile alone."""
    import hashlib, winreg
    target = url+'operations'
    browsers = [('chrome.exe', 'Google/Chrome/Application'),
                ('msedge.exe', 'Microsoft/Edge/Application')]
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                r'Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice') as key:
            if winreg.QueryValueEx(key, 'ProgId')[0].lower().startswith('msedge'):
                browsers.reverse()
    except OSError:
        pass
    identity = hashlib.sha256(str(home).casefold().encode()).hexdigest()[:16]
    for exe, folder in browsers:
        for variable in ('ProgramW6432', 'ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
            root = os.environ.get(variable)
            if not root:
                continue
            browser = Path(root)/folder/exe
            if not browser.is_file():
                continue
            profile = Path(os.environ['LOCALAPPDATA'])/'SangamEdge'/identity/exe[:-4]
            try:
                profile.mkdir(parents=True, exist_ok=True)
                env = os.environ.copy()
                env.pop('EDGE_OWNER', None)
                # Do not pass the frozen application's DLL directory to the browser.
                import ctypes
                kernel = ctypes.WinDLL('kernel32')
                kernel.SetDllDirectoryW(None)
                try:
                    subprocess.Popen([str(browser), f'--user-data-dir={profile}',
                        '--disable-extensions', '--no-first-run', '--no-default-browser-check',
                        '--disable-sync', '--app='+target], cwd=browser.parent, env=env,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                finally:
                    kernel.SetDllDirectoryW(ctypes.c_wchar_p(sys._MEIPASS))
                print('Opening dedicated dashboard with extensions disabled:', exe)
                return
            except OSError as error:
                print('Browser launch failed:', error)
    print('Chrome/Edge unavailable. Opening default browser with its usual extensions.')
    os.startfile(target)

def spawn(*args, **kwargs):
    if closing:
        raise RuntimeError('Application is closing')
    child = subprocess.Popen(*args, **kwargs)
    children[child.pid] = child
    return child

def alive(pid):
    return pid in children and children[pid].poll() is None

def finish(pid, grace=12):
    if alive(pid):
        Path(f'logs/{pid}.stop').touch()
        proc = children[pid]
        try:
            proc.wait(timeout=max(grace, 12))
        except subprocess.TimeoutExpired:
            print('Worker did not exit in time, closing owned process', pid)
            proc.terminate()
            proc.wait()

def worker():
    import importlib
    module = sys.argv[3]
    if module not in ('src.unified_worker','src.item_groups','src.count','src.app','src.test_mode','src.s2t_sync'):
        raise ValueError('Unknown worker')
    sys.argv = sys.argv[3:]
    marker = Path(f'logs/{os.getpid()}.stop')
    if os.environ.get('EDGE_OWNER'):
        import ctypes
        k = ctypes.WinDLL('kernel32')
        k.OpenProcess.restype = ctypes.c_void_p
        handle = k.OpenProcess(0x100000, False, int(os.environ['EDGE_OWNER']))
        def monitor():
            while not marker.exists() and handle and k.WaitForSingleObject(ctypes.c_void_p(handle),250)==258:
                pass
            marker.unlink(missing_ok=True)
            _thread.interrupt_main()
        threading.Thread(target=monitor,daemon=True).start()
    from src import platform_compat
    platform_compat.pid_alive = alive
    platform_compat.terminate_tree = finish
    try:
        return importlib.import_module(module).main()
    except KeyboardInterrupt:
        return 0

def acquire(lock):
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        return True
    except OSError:
        return False

def preflight():
    if not (home/'version.json').is_file():
        raise RuntimeError('Missing version.json. Extract the complete release.')
    import onnxruntime as ort, cv2
    for f in json.loads((home/'BUILD_MANIFEST.json').read_text())['models']:
        if (home/f['path']).stat().st_size != f['bytes']:
            raise RuntimeError('Incomplete model: '+f['path'])
    if not cv2.videoio_registry.hasBackend(cv2.CAP_FFMPEG):
        raise RuntimeError('Missing OpenCV FFmpeg backend')
    print('Checking CPU inference...')
    ort.InferenceSession(str(home/'models/yolov8s-worldv2_boxes.onnx'),providers=['CPUExecutionProvider'])
    import socket
    for attempt in range(11):
        with socket.socket() as check:
            try:
                check.bind(('127.0.0.1',port))
                return
            except OSError as e:
                if attempt==10:
                    raise RuntimeError(f'Port {port} is busy. Close the other copy or free this port and retry.') from e
        time.sleep(1)

def lan_ipv4s():
    """Return non-loopback local IPv4 addresses sorted with the primary Wi-Fi/LAN IP first."""
    import socket
    ips = []
    try:
        for target in ('192.168.1.1', '10.0.0.1', '172.16.0.1'):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((target, 80))
                ip = s.getsockname()[0]
                if ip and not ip.startswith('127.') and ip not in ips:
                    ips.append(ip)
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith('127.') and not ip.startswith('169.254.') and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


def serve():
    global closing
    from src import console, runner
    # Legacy cleanup searches all python.exe processes. Only manage our own children.
    console.site_api._kill_stale_test_processes = lambda **kwargs: []
    runner.venv_python = lambda: sys.executable
    runner.alive, runner.terminate_tree = alive, finish
    os.environ['EDGE_OWNER'] = str(os.getpid())
    # Never auto-resume an un-finished delivery when START_APPLICATION.bat starts cold.
    try:
        from contextlib import closing
        from datetime import datetime
        import sqlite3
        cfg_p = Path('data/config.db')
        if cfg_p.is_file():
            with closing(sqlite3.connect(cfg_p, timeout=5)) as cdb:
                cdb.execute("DELETE FROM settings WHERE key LIKE 'belt.%.delivery' OR key LIKE 'belt.%.expected' OR key LIKE 'belt.%.session'")
                cdb.commit()
        belt_p = Path('data/belt_items.db')
        if belt_p.is_file():
            with closing(sqlite3.connect(belt_p, timeout=5)) as bdb:
                if bdb.execute("SELECT 1 FROM sqlite_master WHERE name='deliveries'").fetchone():
                    bdb.execute("UPDATE deliveries SET ended=? WHERE ended IS NULL",
                                (datetime.now().astimezone().isoformat(timespec='seconds'),))
                    bdb.commit()
    except Exception as exc:
        print('Cold delivery reset warning:', exc)
    host = os.environ.get('SANGAM_EDGE_HOST', '0.0.0.0')
    sys.argv = [sys.executable,'--no-open','--host',host,'--port',str(port)]
    errors = []
    class Server(console.LocalHTTPServer):
        def serve_forever(self):
            def control():
                try:
                    http = build_opener(ProxyHandler({}))
                    for path in ('','operations','static/app.js','static/app.css','api/auth/state'):
                        with http.open(url+path,timeout=15) as r:
                            if r.status != 200 or not r.read():
                                raise RuntimeError('Cannot load '+path)
                    Path('logs/ready.pid').write_text(str(os.getpid()))
                    print('Ready at',url+'operations','- Use STOP_APPLICATION.bat to exit.')
                    print('Site Console (admin/settings):',url+'#/overview')
                    for lip in lan_ipv4s():
                        print(f'Wi-Fi / LAN Deliveries Dashboard: http://{lip}:{port}/operations')
                        print(f'Wi-Fi / LAN Site Console:         http://{lip}:{port}/#/overview')
                    if not os.environ.get('SANGAM_TEST_NO_BROWSER'):
                        open_dashboard()
                    while not stop.exists():
                        time.sleep(.3)
                except Exception as exc:
                    traceback.print_exc()
                    errors.append(exc)
                self.shutdown()
            threading.Thread(target=control,daemon=True).start()
            super().serve_forever()
    console.LocalHTTPServer = Server
    try:
        result = console.main()
        if errors:
            raise errors[0]
        return result
    finally:
        closing = True
        Path('logs/ready.pid').unlink(missing_ok=True)
        for pid in list(children):
            if alive(pid):
                Path(f'logs/{pid}.stop').touch()
        for pid in list(children):
            finish(pid)
        stop.unlink(missing_ok=True)

def launch():
    # Browser and terminal lifetimes are independent of counting.
    ready = Path('logs/ready.pid')
    with open('logs/instance.lock','a+b') as lock:
        starting = acquire(lock)
        if starting:
            ready.unlink(missing_ok=True)
    child=None
    if starting:
        with open('logs/launcher.log','ab') as log:
            child=subprocess.Popen([sys.executable,'--background'], cwd=home,
                creationflags=subprocess.CREATE_NO_WINDOW,stdin=subprocess.DEVNULL,
                stdout=log,stderr=subprocess.STDOUT)
    http=build_opener(ProxyHandler({}))
    for attempt in range(1200):
        if ready.exists() and not stop.exists():
            try:
                with http.open(url+'api/auth/state',timeout=3) as response:
                    if response.status==200 and 'authenticated' in json.load(response):
                        print('Ready at',url+'operations')
                        if not os.environ.get('SANGAM_TEST_NO_BROWSER'): open_dashboard()
                        return 0
            except (OSError,ValueError):
                pass
        if child and child.poll() not in (None,0):
            break
        if attempt%40==0: print("Waiting for database and dashboard...",flush=True)
        time.sleep(.5)
    print("Startup did not complete. Check the logs in",pg.ROOT/'logs')
    logs = [p for p in Path('logs').glob('*.log')
            if p.name in ('startup.log','background.log','launcher.log') and p.stat().st_size]
    if logs:
        log=max(logs,key=lambda p:p.stat().st_mtime_ns)
        with log.open('rb') as f:
            f.seek(max(0,log.stat().st_size-1200))
            print(log.name, f.read().decode('utf8',errors='replace'))
    return 1

def main():
    pg.prepare()
    os.chdir(pg.ROOT)
    if '--background' in sys.argv:
        sys.stdout = sys.stderr = open('logs/background.log','a',encoding='utf-8',buffering=1)
    for folder in ('logs','data','config','known_faces'):
        Path(folder).mkdir(exist_ok=True)
    if '--launch' in sys.argv:
        return launch()
    for out in (sys.stdout,sys.stderr):
        out.reconfigure(encoding='utf-8',errors='replace',write_through=True)
    if '--setup-lan' in sys.argv:
        from src.operations import setup
        setup()
        return 0
    if '--background' in sys.argv:
        os.environ['SANGAM_TEST_NO_BROWSER']='1'
    if sys.argv[1:3] == ['-u','-m']:
        try:
            return worker()
        finally:
            pg.close()
    with open('logs/instance.lock','a+b') as lock:
        if '--stop' in sys.argv:
            if acquire(lock):
                if pg.verified_local_server():
                    pg.command('pg_ctl','-D',pg.PGDATA,'-m','fast','-w','stop')
                    print('Stopped the remaining portable database.')
                else:
                    print('Already stopped.')
                Path('logs/ready.pid').unlink(missing_ok=True)
                return 0
            stop.touch()
            for _ in range(1200):
                time.sleep(.25)
                if acquire(lock):
                    print('Stopped.')
                    return 0
            raise RuntimeError('Still stopping. See logs/startup.log')
        if not acquire(lock):
            if '--backup' in sys.argv or '--restore' in sys.argv:
                raise RuntimeError('Stop the application before database maintenance.')
            print('This copy is already starting or running at',url)
            try:
                with build_opener(ProxyHandler({})).open(url+'api/auth/state',timeout=3) as response:
                    if response.status == 200:
                        open_dashboard()
            except OSError:
                print('Waiting for startup in the original console window.')
            return 0
        stop.unlink(missing_ok=True)
        Path('logs/ready.pid').unlink(missing_ok=True)
        for stale in Path('logs').glob('*.stop'):
            if stale.stem.isdecimal():
                stale.unlink(missing_ok=True)
        log = open('logs/startup.log','a',encoding='utf-8',buffering=1)
        class Tee:
            def write(self,s):
                log.write(s)
                if sys.__stdout__:
                    sys.__stdout__.write(s)
                    sys.__stdout__.flush()
            def flush(self):
                log.flush()
        sys.stdout = sys.stderr = Tee()
        print(time.ctime(),'Starting Sangam Conveyor Belt')
        from ledger import Replicator
        import upgrade
        print('Persistent storage:',pg.ROOT)
        maintenance=any(flag in sys.argv for flag in ('--backup','--restore'))
        if not maintenance:
            preflight()
            upgrade.stage_legacy()
        elif not pg.CONFIG.exists():
            raise RuntimeError('Start the application once before maintenance.')
        with pg.server():
            upgrade.import_legacy()
            if '--restore' in sys.argv:
                filename = input('Full path to a trusted Sangam .dump (restores a separate database): ')
                pg.restore(Path(filename.strip().strip('"')))
                return 0
            if '--backup' in sys.argv:
                Replicator().drain()
                pg.backup()
                return 0
            with Replicator():
                return serve()

if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
