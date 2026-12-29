from pathlib import Path
import shutil, sys, re, subprocess, json, datetime, time, importlib.metadata as md

def rename_release(source, target):
    # Windows scanners can temporarily hold newly created files open.
    for attempt in range(31):
        try:
            source.rename(target)
            return
        except PermissionError:
            if attempt == 30 or target.exists():
                raise
            time.sleep(1)
base = Path.cwd()
import hashlib, os, struct
from concurrent.futures import ThreadPoolExecutor
pg = Path(os.environ.get("SANGAM_POSTGRES",r"C:\Program Files\PostgreSQL\18"))
version=subprocess.check_output([pg/'bin/postgres.exe','--version'],text=True).strip()
if not re.search(r'\b18\.',version): raise RuntimeError(version)
with (pg/'bin/postgres.exe').open('rb') as binary:
    binary.seek(60)
    binary.seek(struct.unpack('<I',binary.read(4))[0]+4)
    if binary.read(2)!=b'\x64\x86': raise RuntimeError('PostgreSQL x64 required')
for tool in ('postgres','pg_ctl','initdb','pg_dump','pg_restore','psql','pg_isready'):
    if not (pg/'bin'/(tool+'.exe')).is_file(): raise FileNotFoundError(tool)
for pin in Path('portable/requirements-build.txt').read_text().splitlines():
    package,expected=pin.split('==')
    if md.version(package)!=expected: raise RuntimeError('Build environment needs '+pin)
models = Path(sys.argv[1]).resolve()
work = base / '.edge-work'
work.mkdir(exist_ok=True)
import release, upgrade
lock=release.lock(work)
pack='--release' in sys.argv
number=release.next_version(base)
print('Preparing Sangam',number)
if pack:
    rar=release.archiver()
src = work/'src'
if src.exists():
    shutil.rmtree(src)
shutil.copytree('AnimeshaEdge/src',src,ignore=shutil.ignore_patterns('__pycache__','training','*.db'))
# Adapt only the staged copy so the installed service and checkout stay unchanged.
for f in src.rglob('*.py'):
    s = f.read_text(encoding='utf-8')
    s = re.sub(r'from (ai|tracking|benchmarking|geometry)\.',r'from src.\1.',s)
    s = s.replace('Path(__file__).resolve().parent.parent.parent','Path.cwd()')
    s = s.replace('Path(__file__).resolve().parent.parent','Path.cwd()')
    s = s.replace('PROJECT = HERE.parent','PROJECT = Path.cwd()')
    s = s.replace('r"C:\\Animesha\\','r"')
    model_root='__import__("pathlib").Path(__import__("os").environ["SANGAM_HOME"]) / "models"'
    for ref in ['Path.cwd() / "models"','ROOT_DIR / "models"','Path("models")']:
        s=s.replace(ref, '('+model_root+')')
    s=s.replace('set_models_dir(r"models")','set_models_dir(str('+model_root+'))')
    s=s.replace('default="models"','default=str('+model_root+')')
    s=s.replace('models_dir: str | Path = "models"','models_dir: str | Path = str('+model_root+')')
    if f.name == 'runner.py':
        s = s.replace('subprocess.Popen(', '__import__("__main__").spawn(')
    f.write_text(s,encoding='utf-8')
shutil.copyfile('portable/entry.py',work/'entry.py')
for module in ('pg_runtime','ledger','upgrade'):
    shutil.copyfile('portable/'+module+'.py',work/(module+'.py'))
out = work/'release'/'dist'
if out.exists():
    shutil.rmtree(out)
cmd = [sys.executable,'-m','PyInstaller','--noconfirm','--onedir','--name','AnimeshaEdge',
       '--distpath',str(out),'--workpath',str(work/'cache'),'--specpath',str(work),
       '--paths',str(work),'--icon',str(base/'AnimeshaEdge/assets/animesha.ico')]
cmd.extend(['--collect-all','psycopg_binary','--hidden-import','psycopg_pool'])
cmd.extend(['--exclude-module','openvino.tools','--exclude-module','openvino.frontend.pytorch'])
ov_dist = md.distribution('openvino')
ov_libs = Path(ov_dist.locate_file('openvino/libs'))
for lib in ('openvino.dll','openvino_intel_gpu_plugin.dll','openvino_intel_cpu_plugin.dll',
            'openvino_onnx_frontend.dll','openvino_ir_frontend.dll','tbb12.dll',
            'tbbbind_2_5.dll','tbbmalloc.dll','cache.json'):
    cmd.extend(['--add-data', str(ov_libs/lib)+';openvino/libs'])
for module in ('app','count','item_groups','unified_worker','s2t_sync','test_mode','benchmark_api'):
    cmd.extend(['--hidden-import','src.'+module])
for asset in ('web/index.html','web/app.js','web/app.css','web/operations.html','console.html','dashboard.html'):
    cmd.extend(['--add-data',str(src/asset)+';src/'+str(Path(asset).parent)])
subprocess.run(cmd+[str(work/'entry.py')],check=True,cwd=work)
rename_release(out/'AnimeshaEdge',out/'runtime')
import dvr
dvr.apply(out)
for folder in ('data','logs','config','models'):
    (out/folder).mkdir()
for name in ('face_detection_yunet_2023mar','face_recognition_sface_2021dec','emotion-ferplus-8',
             'ediffiqa_tiny_jun2024','image_classification_mobilenetv2_2022apr','object_detection_yolox_2022nov',
             'person_reid_youtu_2021nov','text_detection_en_ppocrv3_2023may','text_recognition_CRNN_EN_2021sep',
             'yolov8m-worldv2_512_boxes','yolov8m-worldv2_boxes','yolov8s-worldv2_boxes',
             'yolov8s-worldv2_industrial','yolov8m-worldv2_industrial'):
    for ext in (['.onnx','.classes.json'] if name.startswith('yolov8') else ['.onnx']):
        shutil.copyfile(models/(name+ext),out/'models'/(name+ext))
for file in ('START_APPLICATION.bat','STOP_APPLICATION.bat','BACKUP_DATABASE.bat','RESTORE_DATABASE.bat','README.txt',
             'SETUP_LAN.bat','ALLOW_LAN_WIFI.bat','SETUP_STARTUP.bat','startup.ps1','OPERATIONS.txt'):
    shutil.copyfile('portable/'+file,out/file)
for file in ('APPLY_IMOU.bat','RESTORE_IMOU.bat','Belt.ps1','IMOU-Belt.json','README.txt'):
    shutil.copyfile(base/'portable'/'imou'/file, out/('IMOU-README.txt' if file=='README.txt' else file))
ov_license=next(p for p in ov_dist.files if p.as_posix().endswith('.dist-info/licenses/LICENSE'))
shutil.copytree(Path(ov_dist.locate_file(ov_license)).parent,out/'openvino-licenses')
(out/'migrations').mkdir()
for path in upgrade.scripts(base/'portable').values():
    shutil.copy2(path,out/'migrations'/path.name)
shutil.copyfile('portable/database.example.json',out/'config/database.example.json')
def copy_runtime(source):
    dest=out/'postgresql'/source.relative_to(pg)
    dest.parent.mkdir(exist_ok=True,parents=True)
    shutil.copyfile(source,dest)
    if source.suffix in ('.exe','.dll') and source.read_bytes()!=dest.read_bytes():
        raise RuntimeError('PostgreSQL copy verification failed: '+source.name)
with ThreadPoolExecutor(max_workers=8) as executor:
    list(executor.map(copy_runtime,(p for directory in ('bin','share','lib')
        for p in (pg/directory).rglob('*') if p.is_file()
        and not {'pgxs','pkgconfig','doc'}.intersection(p.parts)
        and p.suffix not in ('.lib','.a','.log','.pdb') and p.name!='pg_service.conf')))
for license in ('server_license.txt','commandlinetools_3rd_party_licenses.txt'):
    shutil.copy2(pg/license,out/'postgresql'/license)
deps = {n:md.version(n) for n in ('numpy','opencv-python','scipy','onnxruntime','protobuf','flatbuffers','packaging','pyinstaller','pyinstaller-hooks-contrib')}
deps.update({n:md.version(n) for n in ('psycopg','psycopg-binary','psycopg-pool','typing-extensions','tzdata','cryptography','cffi','pycparser')})
with (out/'THIRD_PARTY_LICENSES.txt').open('w',encoding='utf-8') as fp:
    print(version,'see postgresql/server_license.txt and commandlinetools_3rd_party_licenses.txt',file=fp)
    print('Review model redistribution rights separately before delivery. Model files supplied by operator.',file=fp)
    def include(p):
        print('\n',p.name,'\n',p.read_text(encoding='utf-8',errors='replace'),file=fp)
    include(Path(sys.base_prefix)/'LICENSE.txt')
    for n in deps:
        print(n,deps[n],file=fp)
        d = md.distribution(n)
        for f in d.files:
            if f.name.lower().startswith(('license','copying','thirdpartynotices','notice')) and f.suffix not in ('.py','.pyc'):
                include(Path(d.locate_file(f)))
metadata=dict(version=number,migrations=upgrade.hashes(upgrade.scripts(out)),postgresql=version)
(out/'version.json').write_text(json.dumps(metadata,indent=2))
files = sorted(p.relative_to(out).as_posix() for p in out.rglob('*') if p.is_file())
assert not any(f.endswith(('.db','.env','.npz')) or ('/src/' in f and f.endswith('.py')) for f in files)
stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
(out/'BUILD_MANIFEST.json').write_text(json.dumps(dict(build=stamp,version=number,python=sys.version,dependencies=deps,
    models=[dict(path=f,bytes=(out/f).stat().st_size) for f in files if f.startswith('models/')],
    postgresql=version,files=files+['BUILD_MANIFEST.json','SHA256SUMS.txt']),indent=2))
def digest(name):
    with (out/name).open('rb') as file:
        return hashlib.file_digest(file,'sha256').hexdigest()+'  '+name
with ThreadPoolExecutor(max_workers=8) as executor, (out/'SHA256SUMS.txt').open('w',encoding='utf-8') as sums:
    for line in executor.map(digest,files+['BUILD_MANIFEST.json']):
        print(line,file=sums)
dest = base/'dist'
if pack:
    release.smoke(out)
    partial,final=release.archive(base,out,rar,number)
backup = base/'_backups'/('dist-'+stamp)
if dest.exists():
    backup.parent.mkdir(exist_ok=True)
    rename_release(dest,backup)
try:
    rename_release(out,dest)
    if pack:
        rename_release(partial,final)
except Exception:
    if dest.exists() and not out.exists():
        rename_release(dest,out)
    if backup.exists():
        rename_release(backup,dest)
    raise
print('Built',dest)
if pack:
    print('Verified release ready to share:',final)

