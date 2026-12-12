"""固定workspace UUIDだけを置換する。nginxの$変数をenvsubstで消さない。"""
import argparse
import os
from pathlib import Path
import re
from uuid import UUID

_SAFE_UPSTREAM_RE = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*:\d{1,5}$')


def render(template,a,b):
    """既存の純粋な文字列変換APIを維持する。任意upstreamは受け取らない。"""
    if any(str(UUID(value))!=value for value in (a,b)) or a==b:raise ValueError('Distinct workspace UUIDs required')
    return template.replace('${WORKSPACE_A_ID}',a).replace('${WORKSPACE_B_ID}',b)


def render_dynamic(template, workspaces):
    """動的配備済みworkspace群（UUIDと検証済み内部upstreamのみ）からnginx設定を生成する。"""
    seen_ws = set()
    seen_up = set()
    auth_blocks = []
    route_blocks = []
    upstream_blocks = []
    for idx, (ws_id, upstream) in enumerate(workspaces):
        if str(UUID(ws_id)) != ws_id or ws_id in seen_ws:
            raise ValueError('Distinct canonical workspace UUIDs required')
        if not isinstance(upstream, str) or not _SAFE_UPSTREAM_RE.fullmatch(upstream) or upstream in seen_up:
            raise ValueError('Distinct validated internal upstream required')
        seen_ws.add(ws_id)
        seen_up.add(upstream)
        tag = f'dyn_{idx}'
        pool = 'editor_' + UUID(ws_id).hex
        upstream_blocks.append(
            f'  upstream {pool} {{\n'
            f'    zone {pool} 64k;\n'
            f'    resolver 127.0.0.11 valid=5s ipv6=off;\n'
            f'    server {upstream} resolve;\n'
            f'  }}\n'
        )
        auth_blocks.append(
            f'    location = /_editor_{tag}_auth {{\n'
            f'      internal;\n'
            f'      proxy_pass http://backend_upstream/api/editor-gateway/{ws_id};\n'
            f'      proxy_http_version 1.1;\n'
            f'      proxy_set_header Connection "";\n'
            f'      proxy_set_header X-Editor-Lease-Probe "";\n'
            f'      proxy_set_header X-Editor-Auth-Request "1";\n'
            f'      proxy_pass_request_body off;\n'
            f'      proxy_set_header Content-Length \'\';\n'
            f'      proxy_set_header Cookie $http_cookie;\n'
            f'    }}'
        )
        route_blocks.append(
            f'    location /code-server/{ws_id}/ {{\n'
            f'      error_page 418 = @{tag}_socket;\n'
            f'      if ($http_upgrade = websocket) {{ return 418; }}\n'
            f'      auth_request /_editor_{tag}_auth;\n'
            f'      proxy_pass http://{pool}/;\n'
            f'      proxy_http_version 1.1;\n'
            f'      proxy_set_header Host $host;\n'
            f'      proxy_set_header Upgrade $http_upgrade;\n'
            f'      proxy_set_header Connection $connection_upgrade;\n'
            f'      proxy_set_header X-Forwarded-Proto https;\n'
            f'      proxy_set_header X-Forwarded-Host $http_host;\n'
            f'      proxy_read_timeout 60s;\n'
            f'      proxy_cookie_path ~^/$ /code-server/{ws_id}/;\n'
            f'      proxy_cookie_flags code-server-session secure httponly;\n'
            f'    }}\n'
            f'    location @{tag}_socket {{\n'
            f'      proxy_pass http://session-gateway:8090;\n'
            f'      proxy_http_version 1.1;\n'
            f'      proxy_set_header Upgrade $http_upgrade;\n'
            f'      proxy_set_header Connection $connection_upgrade;\n'
            f'      proxy_set_header Origin $http_origin;\n'
            f'    }}'
        )
    marker_start = '    location = /_editor_a_auth {'
    marker_end = '    location /code-server/ { return 403; }'
    if marker_start not in template or marker_end not in template:
        raise ValueError('Template markers not found')
    prefix = template.split(marker_start, 1)[0]
    marker = '  upstream backend_upstream {'
    if prefix.count(marker) != 1:
        raise ValueError('HTTP upstream marker not found')
    prefix = prefix.replace(marker, ''.join(upstream_blocks) + marker)
    suffix = marker_end + template.split(marker_end, 1)[1]
    dynamic_body = '\n'.join(auth_blocks + route_blocks)
    return prefix + (dynamic_body + '\n' if dynamic_body else '') + suffix


def render_file(a,b,output):
    output=Path(output)
    if output.exists() or any(p.is_symlink() for p in [output,*output.parents]):raise ValueError('New configuration required')
    template=Path(__file__).with_name('nginx.conf.template').read_text(encoding='utf-8')
    if any(marker not in template for marker in ('${WORKSPACE_A_ID}','${WORKSPACE_B_ID}')):raise ValueError('Template mismatch')
    template=render(template,a,b)
    fd=os.open(output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w',encoding='utf-8',newline='\n') as stream:stream.write(template)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--a');parser.add_argument('--b');parser.add_argument('--output',required=True)
    args=parser.parse_args()
    try:render_file(args.a or os.environ['WORKSPACE_A_ID'],args.b or os.environ['WORKSPACE_B_ID'],args.output)
    except Exception:raise SystemExit('固定gateway設定の作成を拒否しました') from None
