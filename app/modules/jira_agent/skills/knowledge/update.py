"""Replace only managed knowledge, with an on-host backup and rollback."""

from __future__ import annotations

import base64
import json
from pathlib import PurePosixPath
from typing import Any

from . import pack as packs

_SCRIPT = r"""
import base64, fcntl, hashlib, json, os, pathlib, shutil, sys
root=pathlib.Path(sys.argv[1]).resolve(); operation=sys.argv[2]; uid=sys.argv[3]
assert root.is_absolute() and root != pathlib.Path('/')
area=root/'.skill-updates'; area.mkdir(exist_ok=True,mode=0o700)
assert not area.is_symlink()
with (area/'lock').open('a') as lock:
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 active=area/'active'
 stage=area/uid
 assert not stage.is_symlink()
 if operation!='finalize': assert stage.is_dir()
 paths=['AGENTS.md','.agents/skills','.skill-version.json']
 def restore():
  journal=json.loads((stage/'journal.json').read_text())
  for name in reversed(journal):
   dest=root/name; old=stage/'before'/name
   if old.exists():
    if dest.is_dir(): shutil.rmtree(dest)
    elif dest.exists(): dest.unlink()
    dest.parent.mkdir(parents=True,exist_ok=True)
    os.replace(old,dest)
   elif name=='.skill-version.json':
    dest.unlink(missing_ok=True)
  (stage/'rolled-back').touch()
  if active.exists() and active.read_text()==uid: active.unlink()
 if operation=='finalize':
  assert not active.exists() or active.read_text()==uid
  active.unlink(missing_ok=True)
 elif operation=='rollback':
  assert not active.exists() or active.read_text()==uid
  restore()
 else:
  assert operation=='apply'
  payload=json.loads((stage/'pack.json').read_text())
  current={}
  for path in [root/'AGENTS.md',*sorted((root/'.agents/skills').rglob('*'))]:
   if (
    '__pycache__' in path.parts
    or path.suffix=='.pyc'
    or '.git' in path.parts
    or path.name in ('.env','auth.json')
   ):
    continue
   assert not path.is_symlink()
   if path.is_file():
    current[path.relative_to(root).as_posix()]=[
     hashlib.sha256(path.read_bytes()).hexdigest(),
     path.stat().st_mode&0o777,
    ]
  assert current==payload['expected'], 'skill changed since preview'
  assert not (root/'.agents').is_symlink() and not (root/'.agents/skills').is_symlink()
  new=stage/'after'; new.mkdir()
  for name,encoded in payload['files'].items():
   path=pathlib.PurePosixPath(name)
   assert not path.is_absolute() and '..' not in path.parts
   assert name=='AGENTS.md' or name.startswith('.agents/skills/')
   dest=new/name; dest.parent.mkdir(parents=True,exist_ok=True)
   dest.write_bytes(base64.b64decode(encoded,validate=True)); dest.chmod(payload['modes'][name])
  (new/'.skill-version.json').write_text(json.dumps({'source':'uploaded','sha256':payload['after_id'],'commit':''}))
  assert not active.exists(), 'another skill update is in progress'
  active.write_text(uid)
  journal=[]
  try:
   for name in paths:
    dest=root/name; old=stage/'before'/name
    old.parent.mkdir(parents=True,exist_ok=True)
    journal.append(name); (stage/'journal.json').write_text(json.dumps(journal))
    if dest.exists(): os.replace(dest,old)
    os.replace(new/name,dest)
   (stage/'applied').touch()
  except BaseException:
   restore(); raise
 print(json.dumps({'operation':operation,'ok':True}))
"""


async def idle(client: Any, backend: str, root: str = "") -> None:
    if backend == "opencode":
        for directory in sorted({client.directory, root} - {""}):
            statuses = await client._api("GET", "/session/status", directory=directory)
            if not isinstance(statuses, dict) or any(
                not isinstance(v, dict) or v.get("type") != "idle" for v in statuses.values()
            ):
                raise ValueError("执行服务仍有任务运行，待空闲后再更新 Skill")
        return
    cursor = None
    while True:
        response = await client.request(
            "thread/loaded/list", {"limit": 100, **({"cursor": cursor} if cursor else {})}
        )
        if not isinstance(response.get("data"), list):
            raise ValueError("无法确认 Codex 的运行状态，未更新 Skill")
        for tid in response["data"]:
            record = await client.request("thread/read", {"threadId": tid, "includeTurns": False})
            status = record.get("thread", {}).get("status", {}).get("type")
            if status not in ("idle", "notLoaded"):
                raise ValueError("执行服务仍有任务运行或状态未确认，待空闲后再更新 Skill")
        cursor = response.get("nextCursor")
        if not cursor:
            return


async def stage(
    client: Any,
    root: str,
    uid: str,
    before: dict[str, Any],
    after: dict[str, Any],
) -> None:
    path = str(PurePosixPath(root, ".skill-updates", uid))
    payload = {
        "after_id": packs.digest(after),
        "files": {p: base64.b64encode(v).decode() for p, v in packs.content(after).items()},
        "modes": {
            p: after.get("modes", {}).get(p, 0o755 if p in after.get("executable", []) else 0o644)
            for p in packs.content(after)
        },
        "expected": {p: [before["hashes"][p], before["modes"][p]] for p in before["hashes"]},
    }
    await client.create_directory(path)
    await client.write_file(path + "/pack.json", json.dumps(payload).encode())


async def run_operation(client: Any, root: str, uid: str, operation: str) -> None:
    result = await client.exec_command(
        ["python3", "-c", _SCRIPT, root, operation, uid], timeout_ms=60000
    )
    if result.get("exitCode") != 0:
        raise ValueError(
            "Skill 更新未完成：目录已变化、无写权限或替换失败，请重新读取部署内容后重试"
        )
