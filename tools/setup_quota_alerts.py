"""Install a read-only Cloudflare Analytics token without plaintext files or logs."""
import argparse
import getpass
import json
from pathlib import Path
import subprocess
import httpx
ROOT = Path(__file__).resolve().parent.parent

def main():
    parser=argparse.ArgumentParser(description='Cloudflare quota alerts: secure setup')
    parser.add_argument('--node',default='node')
    args=parser.parse_args()
    token=getpass.getpass('Cloudflare API token (Account Analytics Read only): ').strip()
    if not token: raise SystemExit('No token entered')
    with httpx.Client(timeout=30,headers={'Authorization':'Bearer '+token}) as client:
        response=client.get('https://api.cloudflare.com/client/v4/accounts')
        data=response.json()
        accounts=data.get('result') or []
        # Analytics-only tokens can lack Account Settings Read; account ID is not a secret.
        account=accounts[0]['id'] if response.is_success and len(accounts)==1 else input('Cloudflare Account ID: ').strip()
        if len(account)!=32 or any(c not in '0123456789abcdef' for c in account): raise SystemExit('Invalid Account ID')
        from datetime import datetime, timezone
        day=datetime.now(timezone.utc).date().isoformat()
        query='query($a:string!,$start:Time!,$day:Date!){viewer{accounts(filter:{accountTag:$a}){workersInvocationsAdaptive(limit:1,filter:{datetime_geq:$start}){sum{requests}} d1AnalyticsAdaptiveGroups(limit:1,filter:{date_geq:$day,date_leq:$day}){sum{rowsRead rowsWritten}} queueMessageOperationsAdaptiveGroups(limit:1,filter:{datetime_geq:$start}){sum{billableOperations}}}}}'
        result=client.post('https://api.cloudflare.com/client/v4/graphql',json={'query':query,'variables':{'a':account,'start':day+'T00:00:00Z','day':day}})
        body=result.json()
        if not result.is_success or body.get('errors') or not body.get('data',{}).get('viewer',{}).get('accounts'): raise SystemExit('Analytics access not confirmed; no secrets uploaded')
    process=subprocess.run([args.node,str(ROOT/'cloud/node_modules/wrangler/bin/wrangler.js'),'secret','bulk','--config',str(ROOT/'cloud/wrangler.toml')],cwd=ROOT,input=json.dumps({'CLOUDFLARE_ANALYTICS_TOKEN':token,'CLOUDFLARE_ACCOUNT_ID':account}),text=True,capture_output=True,timeout=120)
    if process.returncode: raise SystemExit('Secret upload failed; token was not printed')
    print('Read-only analytics configured. Alerts are checked hourly, including at night.')

if __name__=='__main__': main()
