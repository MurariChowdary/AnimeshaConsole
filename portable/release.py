"""Build-time release checks. Never run the staged app against operator data."""
import json, msvcrt, os, shutil, socket, subprocess, tempfile, time, uuid
from pathlib import Path
from urllib.request import build_opener, ProxyHandler
import upgrade

def lock(work):
    fd=(work/'build.lock').open('a+b')
    fd.seek(0)
    msvcrt.locking(fd.fileno(),msvcrt.LK_NBLCK,1)
    return fd

def next_version(base):
    versions=[upgrade.version_number(p.stem.removeprefix('Sangam-v'))
              for p in (base/'releases').glob('Sangam-v*.rar')]
    old=base/'dist/version.json'
    if old.exists():
        meta=json.loads(old.read_text())
        versions.append(upgrade.version_number(meta['version']))
        current=upgrade.hashes(upgrade.scripts(base/'portable'))
        if any(current.get(k)!=v for k,v in meta['migrations'].items()):
            raise ValueError('Keep released SQL unchanged. Append a new migration.')
    a,b,c=max(versions,default=(1,0,-1))
    return '.'.join(map(str,max((1,2,15),(a,b,c+1))))

def archiver():
    tool=Path(os.environ['ProgramFiles'])/'WinRAR/Rar.exe'
    if tool.is_file(): return tool
    if shutil.which('rar.exe'): return shutil.which('rar.exe')
    raise RuntimeError('Install WinRAR on the build computer.')

def smoke(out):
    print('Testing packaged database and dashboard in isolated storage...')
    state=Path(tempfile.mkdtemp(prefix='Sangam build '))
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port=sock.getsockname()[1]
    env=dict(os.environ,SANGAM_STATE=str(state),SANGAM_EDGE_PORT=str(port),SANGAM_TEST_NO_BROWSER='1')
    log=out.parent/'smoke.log'
    opener=build_opener(ProxyHandler({}))
    with log.open('wb') as output:
        proc=subprocess.Popen([out/'runtime/AnimeshaEdge.exe'],cwd=out,env=env,
                              stdout=output,stderr=subprocess.STDOUT)
        try:
            deadline=time.monotonic()+600
            while proc.poll() is None and time.monotonic()<deadline:
                if b'Ready at' in log.read_bytes():
                    with opener.open(f'http://127.0.0.1:{port}/api/auth/state',timeout=10) as response:
                        json.load(response)
                    break
                time.sleep(1)
            else:
                raise RuntimeError('Packaged startup failed, see '+str(log))
        finally:
            if proc.poll() is None and (state/'logs').exists():
                (state/'logs/stop.request').touch()
            if proc.wait(timeout=300):
                raise RuntimeError('Packaged run failed, see '+str(log))
    if (state/'pgdata/postmaster.pid').exists() or not (state/'config/database.ready').exists():
        raise RuntimeError('Database lifecycle failed, see '+str(log))
    shutil.rmtree(state)
    print('Packaged smoke test passed.')

def archive(base,out,rar,version):
    directory=base/'releases'
    directory.mkdir(exist_ok=True)
    target=directory/f'Sangam-v{version}.rar'
    tmp=directory/('.pending-'+uuid.uuid4().hex+'.rar')
    expected={'dist/'+name for name in json.loads((out/'BUILD_MANIFEST.json').read_text())['files']}
    dirs={'dist'} | {'dist/'+p.relative_to(out).as_posix() for p in out.rglob('*') if p.is_dir()}
    if any(p.lower().endswith(('.db','.sqlite','.dump','.env','/database.json')) or
           p.startswith(('dist/data/','dist/logs/','dist/pgdata/','dist/backups/')) for p in expected):
        raise RuntimeError('Unexpected persistent data in release.')
    print('Compressing and checking',target.name)
    try:
        subprocess.run([rar,'a','-cfg-','-idq','-m1','-mt3',tmp,'dist'],cwd=out.parent,check=True)
        subprocess.run([rar,'t','-cfg-','-idq',tmp],check=True)
        names=subprocess.check_output([rar,'lb','-cfg-',tmp],text=True).splitlines()
        actual={name.replace('\\','/').rstrip('/') for name in names}-dirs
        if actual!=expected:
            raise ValueError('RAR inventory mismatch: '+str(sorted(actual^expected)[:8]))
        return tmp,target
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
