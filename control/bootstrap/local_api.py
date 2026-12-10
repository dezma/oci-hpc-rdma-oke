#!/usr/bin/python3.11
"""Call the local Control Center using the operator's group-readable token."""
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import sys

def main(args):
    if len(args) not in (2,3) or args[0] not in ('GET','POST','PUT','PATCH','DELETE') or not args[1].startswith('/api/v1/'):
        raise SystemExit('Usage: oke-hpc-api METHOD /api/v1/path [JSON]')
    token=Path('/etc/oke-hpc-control/admin.token').read_text().strip()
    client=HTTPConnection('127.0.0.1',8000,timeout=180)
    try:
        client.request(args[0],args[1],body=args[2].encode() if len(args)==3 else None,
                       headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
        rsp=client.getresponse(); body=rsp.read().decode()
        if rsp.status < 200 or rsp.status >= 300:
            raise SystemExit(f'HTTP {rsp.status}: {body}')
        try: print(json.dumps(json.loads(body),indent=2))
        except json.JSONDecodeError: print(body,end='')
    finally:
        client.close()
if __name__=='__main__':
    try: main(sys.argv[1:])
    except (OSError,HTTPException,ValueError) as exc: sys.exit(str(exc))
