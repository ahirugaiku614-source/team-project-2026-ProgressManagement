"""既存の専用bridge Editorだけを対象にする管理RPC。秘密値はstdinと管理メモリ内で扱う。"""
import hashlib
import json
import os
from pathlib import Path
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.editor_password_network import PasswordNetwork
from app.provisioner_rpc import validate_personal
from app.submission_provider import ProviderUnavailable
from app.workspace_bootstrap import private_bytes


def require(condition):
    if not condition:
        raise ProviderUnavailable("Ready Editor rollout verification failed")


# 管理側の固定probe imageで、利用者のコードをロードせずRO mountを走査する。
FILES = """import hashlib,os,stat
digest=hashlib.sha256()
def fail(error):raise error
for root,dirs,files,fd in os.fwalk('/data',onerror=fail):
 dirs.sort()
 for name in dirs:
  assert stat.S_ISDIR(os.stat(name,dir_fd=fd,follow_symlinks=False).st_mode)
 for name in sorted(files):
  with os.fdopen(os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd),'rb') as f:
   before=os.fstat(f.fileno())
   assert stat.S_ISREG(before.st_mode) and before.st_nlink==1
   h=hashlib.file_digest(f,'sha256').digest()
   after=os.fstat(f.fileno())
   assert (before.st_size,before.st_mtime_ns,before.st_ctime_ns)==(after.st_size,after.st_mtime_ns,after.st_ctime_ns)
   digest.update(os.fsencode(os.path.relpath(os.path.join(root,name),'/data'))+b'\\0'+h)
print(digest.hexdigest())"""

CONFIG = """import json,os,pathlib,re,sys
path=pathlib.Path('/data/config.yaml')
with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW),'rb') as f:data=f.read(4097)
assert len(data)<=4096
pattern=rb'^hashed-password: (\\S+)$'
old,=re.findall(pattern,data,re.M)
if sys.argv[1]=='read':sys.stdout.buffer.write(old)
else:
 expected,new=json.load(sys.stdin)
 assert old in (expected.encode(),new.encode())
 if old!=new.encode():
  import tempfile
  fd,tmp=tempfile.mkstemp(dir='/data')
  try:
   with os.fdopen(fd,'wb') as f:
    f.write(re.sub(pattern,lambda m:b'hashed-password: '+new.encode(),data,flags=re.M));f.flush();os.fsync(f.fileno())
   os.replace(tmp,path)
   directory=os.open('/data',os.O_RDONLY|os.O_DIRECTORY)
   try:os.fsync(directory)
   finally:os.close(directory)
  finally:
   if os.path.exists(tmp):os.unlink(tmp)"""

COOKIE = """import http.client,json,sys
host,alias=sys.argv[1:]
old,new=json.load(sys.stdin)
def accepted(value):
 conn=http.client.HTTPConnection(host,8080,timeout=2)
 try:
  conn.request('GET','/?folder=/workspace',headers={'Host':alias,'Cookie':'code-server-session='+value})
  response=conn.getresponse(); location=response.getheader('Location','')
  if response.status==200:return True
  if response.status in (301,302,303,307,308) and 'login' in location:return False
  raise RuntimeError('indeterminate')
 finally:conn.close()
print(json.dumps([accepted(old),accepted(new)]))"""

CONNECTIONS = """from pathlib import Path
rows=[line.split() for p in ('tcp','tcp6') for line in Path('/proc/net/'+p).read_text().splitlines()[1:]]
print(sum(r[3]=='01' and (r[1].endswith(':1F9A') or r[2].endswith(':1F90')) for r in rows))"""


def save_record(path, data):
    tmp = path.with_name(secrets.token_hex(16)+'.tmp')
    fd = os.open(tmp, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd,'w') as f:
            json.dump(data,f); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,path)
        directory=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try: os.fsync(directory)
        finally: os.close(directory)
    finally:
        tmp.unlink(missing_ok=True)


def handle(runtime, req):
    op = req['rollout']
    wid = req['workspace_id']
    pin = runtime.settings.get('ready_password_rollout_targets',{}).get(wid)
    require(pin == op['container_id'])
    path=runtime.routes_file.parent/'password-rollouts'/(op['operation_id']+'.json')
    context={k:v for k,v in op.items() if k!='phc'}
    context.update(runtime_binding=runtime._binding(req),deployed=req['editor_password'])
    if req['operation']=='PASSWORD_STATUS':
        record=json.loads(private_bytes(str(path),8192)) if path.exists() else None
        require(record is None or record['context']==context)
        return {'operation_id':op['operation_id'],'container_id':pin,
                'state':record['state'] if record else 'MISSING'}
    import fcntl
    network = PasswordNetwork(runtime)
    cfg = network.pins()


    parent = runtime.routes_file.parent/'password-rollouts'
    parent.mkdir(mode=0o700,exist_ok=True)
    with (parent/(wid+'.lock')).open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        uid = runtime._member_uid(req['member_id'])
        def probe(script, args=(), *, mount=None, writable=False, net='none', data=None):
            command=['docker','run','--rm','-i','--log-driver','none','--pull','never','--read-only','--cap-drop','ALL',
                     '--security-opt','no-new-privileges:true','--pids-limit','16','--memory','64m',
                     '--network',net,'--user',f'{uid}:{uid}']
            if mount:
                command.extend(['--mount','type=bind,src='+str(mount)+',dst=/data'+('' if writable else ',readonly')])
            command.extend(['--entrypoint','python',cfg['probe_image'],'-IB','-c',script,*args])
            result=runtime._run_command(command,input=data,capture_output=True,text=True,timeout=15)
            require(result.returncode==0)
            return result.stdout.strip()
        def free():
            require(probe(CONNECTIONS,net='container:'+cfg['session_gateway'])=='0')
        _,host_root=runtime._member_workspaces_roots(req['member_id'])
        ws=host_root/('w-'+wid)
        config = runtime.host_runtime_root / wid / 'editor-config'
        def start_verified():
            free()
            require(probe(FILES, mount=ws) == op['files'])
            require(probe(CONFIG, ['read'], mount=config) == op['phc'])
            runtime._run_docker(['start', pin])
        if req['operation']=='PASSWORD_APPLY' and path.exists():
            saved=json.loads(private_bytes(str(path),8192))
            require(saved['context']==context)
            row=json.loads(runtime._run_docker(['inspect',pin]).stdout)[0]
            if row['State']['Status']=='exited':
                require(saved['state']=='RESTART_REQUESTED' and row['Id']==pin
                        and row['State']['StartedAt']==saved['started']
                        and row['Config']['Labels'].get('team.provisioning.binding')==runtime._binding(req))
                runtime._check_recovery_containers(req,stopped_editor_id=pin)
                offline=network.topology(req,stopped_editor_id=pin)
                require(offline[:2]==(pin,saved['network_id']))
                start_verified()
        original = runtime.lookup(req)
        require(original is not None)
        runtime._check_recovery_containers(req)
        current = network.measure(req,ready=True)
        require(current[0] == pin)
        free()
        files=probe(FILES,mount=ws)
        result={'operation_id':op['operation_id'],'container_id':pin,'files':files}
        if req['operation']=='PASSWORD_INSPECT':
            return result
        require(files==op['files'])

        record=json.loads(private_bytes(str(path),8192)) if path.exists() else None
        if record:
            require(record['context']==context and record['network_id']==current[1])

        new=op['phc']
        # 古いCookieを再検証できるよう、新版PHCに由来する鍵で操作専用に暗号化する。
        cipher=AESGCM(hashlib.sha256(b'ready-editor-rollout-v1\0'+new.encode()).digest())
        aad=json.dumps(context,sort_keys=True).encode()
        if record:
            blob=bytes.fromhex(record['previous'])
            old=cipher.decrypt(blob[:12],blob[12:],aad).decode()
        else:
            old=probe(CONFIG,['read'],mount=config)
            validate_personal({**req['editor_password'],'phc':old},provision=True)
            require(old!=new)
            nonce=os.urandom(12)
            record={'context':context,'previous':(nonce+cipher.encrypt(nonce,old.encode(),aad)).hex(),
                    'state':'PREPARED','started':current[3],'network_id':current[1]}
        def credentials():
            reply=probe(COOKIE,[current[2],runtime._request_alias(req)],net='container:'+cfg['gateway'],
                        data=json.dumps([old,new]))
            return json.loads(reply)
        if not path.exists():
            require(credentials()==[True,False])
            save_record(path,record)
        if record['state']=='PREPARED':
            require(network.topology(req)==current)
            free()
            probe(CONFIG,['replace'],mount=config,writable=True,data=json.dumps([old,new]))
            if credentials()!=[False,True]:
                record['state']='RESTART_REQUESTED'
                save_record(path,record)
        if record['state']=='RESTART_REQUESTED' and credentials()!=[False,True]:
            require(network.topology(req)==current and record['started']==current[3])
            require(probe(CONFIG,['read'],mount=config)==new and credentials()==[True,False])
            free()
            # 同じID・同じ起動・旧認証が現役の場合だけTERMを送る。停止中は同じIDのstartで復帰する。
            runtime._run_docker(['kill','--signal=TERM',pin])
            while True:
                state=json.loads(runtime._run_docker(['inspect',pin]).stdout)[0]['State']
                if state['Status']=='exited':
                    break
                import time
                time.sleep(min(.2,runtime._remaining()))
            start_verified()
        runtime._await_readiness(req,original)
        after=network.measure(req,ready=True)
        require(after[:3]==current[:3])
        free()
        require(credentials()==[False,True] and probe(FILES,mount=ws)==files)
        require(runtime._lookup_runtime(req)==original)
        record['state']='VERIFIED'
        save_record(path,record)
        return dict(result,state='VERIFIED')
