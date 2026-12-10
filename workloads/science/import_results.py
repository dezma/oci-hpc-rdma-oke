"""Import a science runner CSV from the operator VM into Benchmarks."""
import argparse
import json
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, ProxyHandler, HTTPRedirectHandler, build_opener


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('csv',type=Path,help='Path to the science runner runs.csv')
    args=p.parse_args()
    with args.csv.open('rb') as f:
        raw=f.read(1_000_001)
    if len(raw)>1_000_000: p.error('CSV exceeds 1 MB')
    try:
        token=Path('/etc/oke-hpc-control/admin.token').read_text().strip()
        data=json.dumps({'csv_text':raw.decode('utf-8-sig')}).encode()
        request=Request('http://127.0.0.1:8000/api/v1/benchmarks/imports',data=data,
                        headers={'Content-Type':'application/json','Authorization':'Bearer '+token})
        with build_opener(ProxyHandler({}), LocalOnly()).open(request,timeout=30) as response:
            print('Open Benchmarks → Run history. Experiment:',json.load(response)['id'])
    except HTTPError as error:
        p.exit(1,'Import failed: '+error.read(4096).decode(errors='replace')+'\n')
    except (OSError,UnicodeError,URLError) as error:
        p.exit(1,'Import failed: '+str(error)+'\n')


if __name__=='__main__':
    main()
