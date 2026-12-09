"""Use the user's configured Windows proxy only for outbound public internet."""
import os
from urllib.parse import urlsplit


def internet_proxy():
    candidate=os.environ.get('HTTPS_PROXY') or os.environ.get('https_proxy')
    if not candidate and os.name=='nt':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r'Software\Microsoft\Windows\CurrentVersion\Internet Settings') as key:
                if winreg.QueryValueEx(key,'ProxyEnable')[0]:
                    raw=winreg.QueryValueEx(key,'ProxyServer')[0]
                    choices=dict(item.split('=',1) for item in raw.split(';') if '=' in item)
                    candidate=choices.get('https') or choices.get('http') or (raw if not choices else None)
        except OSError:pass
    if candidate:
        candidate=candidate if '://' in candidate else 'http://'+candidate
        if urlsplit(candidate).scheme in ('http','https'):return candidate
    return None
