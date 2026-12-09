"""Bounded public web search/reading, no browser engine or paid search key."""
import asyncio
import ipaddress
import re
import socket
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from html.parser import HTMLParser
from urllib.parse import urlsplit,urljoin

import httpx


class WebError(ValueError):pass


def search_query(text):
    text=re.sub(r'^\s*(?:пожалуйста[, ]*)?(?:найди|поищи|проверь|ищи|search|find)\s+','',text,flags=re.I)
    text=re.split(r'\b(?:и\s+(?:кратко|подробно)\s+(?:скажи|расскажи|опиши)|дай\s+(?:ссылку|источники)|ответь\s+(?:кратко|подробно))\b',text,maxsplit=1,flags=re.I)[0]
    return re.sub(r'\s+',' ',text).strip(' .?!')[:350]


class Text(HTMLParser):
    def __init__(self):super().__init__();self.skip=0;self.parts=[]
    def handle_starttag(self,tag,attrs):
        if tag in ('script','style','svg','template'):self.skip+=1
        if not self.skip and tag in ('p','div','br','li','tr','h1','h2','h3','pre'):self.parts.append('\n')
    def handle_endtag(self,tag):
        if tag in ('script','style','svg','template'):self.skip=max(0,self.skip-1)
    def handle_data(self,data):
        if not self.skip:self.parts.append(data)
    def text(self):return re.sub(r'\n\s*\n+','\n\n',re.sub(r'[ \t]+',' ',''.join(self.parts))).strip()


def public_url(url):
    if not isinstance(url,str) or len(url)>2048:raise WebError('Некорректный адрес сайта.')
    p=urlsplit(url)
    try:port=p.port
    except ValueError:raise WebError('Некорректный порт.') from None
    if p.scheme not in ('http','https') or not p.hostname or p.username or p.password or port not in (None,80,443):
        raise WebError('Разрешены только публичные HTTP(S)-страницы без паролей в адресе.')
    host=p.hostname.lower().rstrip('.')
    if host=='localhost' or host.endswith(('.localhost','.local','.internal')):raise WebError('Локальные адреса недоступны поисковому инструменту.')
    try:address=ipaddress.ip_address(host)
    except ValueError:address=None
    if address is not None and not address.is_global:raise WebError('Внутренние адреса недоступны поисковому инструменту.')
    return p


class WebTools:
    def __init__(self):self.cache=OrderedDict();self.pages=OrderedDict();self.semaphore=asyncio.Semaphore(2)

    async def fetch(self,url,limit=256000):
        async with self.semaphore,httpx.AsyncClient(timeout=httpx.Timeout(8,connect=4),trust_env=False,follow_redirects=False,headers={'User-Agent':'TelegramBridge-LocalAI/1.0','Accept':'text/html,application/rss+xml,text/plain'}) as client:
            for _ in range(4):
                p=public_url(url)
                try:addresses=await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(p.hostname,p.port or (443 if p.scheme=='https' else 80),family=socket.AF_INET,type=socket.SOCK_STREAM),3)
                except (OSError,TimeoutError):raise WebError('Не удалось определить адрес сайта.') from None
                ips={entry[4][0] for entry in addresses}
                if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):raise WebError('Внутренние адреса недоступны поисковому инструменту.')
                # Pin the checked address, preserving HTTP Host and TLS SNI.
                # This closes the DNS-rebinding gap between checking and connecting.
                address=sorted(ips)[0];target=httpx.URL(url).copy_with(host=address)
                request=client.build_request('GET',target,headers={'Host':p.netloc})
                request.extensions['sni_hostname']=p.hostname
                response=await client.send(request,stream=True)
                try:
                    if response.status_code in (301,302,303,307,308):
                        location=response.headers.get('location')
                        if not location:raise WebError('Пустое перенаправление.')
                        url=urljoin(url,location);continue
                    response.raise_for_status()
                    content_type=response.headers.get('content-type','').lower()
                    if not any(x in content_type for x in ('text/','xml','html')):raise WebError('Сайт вернул не текстовую страницу.')
                    data=bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data)>limit:break
                    encoding=response.encoding or 'utf-8'
                    return url,bytes(data[:limit]).decode(encoding,errors='replace')
                finally:await response.aclose()
            raise WebError('Слишком много перенаправлений.')

    async def search(self,query,domains=()):
        query=search_query(query)
        if not query:raise WebError('Уточните поисковый запрос.')
        anchors=re.findall(r'\b[A-Za-z][A-Za-z0-9+#.-]{2,}\b',query)
        if anchors:
            # Put exact technical names first instead of sending conversational
            # instructions as search terms (RSS search is sensitive to order).
            rest=query
            for word in anchors:rest=rest.replace(word,' ')
            query=' '.join(anchors)+' '+re.sub(r'\s+',' ',rest).strip()
        if not anchors:
            ignored={'официальный','сайт','кратко','подробно','пожалуйста','интернете','интернет','ссылку','источники','последние','сегодня'}
            anchors=[w[:5] for w in re.findall(r'[а-яё]{4,}',query.lower()) if w not in ignored]
        key=(query,tuple(domains));cached=self.cache.get(key)
        if cached and time.monotonic()-cached[0]<300:return cached[1]
        if domains:query+=' ('+' OR '.join('site:'+host for host in domains)+')'
        url=str(httpx.URL('https://www.bing.com/search',params={'q':query,'format':'rss','count':'5','mkt':'ru-RU','setlang':'ru'}))
        _,raw=await self.fetch(url)
        try:root=ET.fromstring(raw)
        except ET.ParseError:raise WebError('Поисковик не вернул результаты. Повторите позже или пришлите ссылку.') from None
        results=[]
        for item in root.findall('.//item')[:5]:
            link=item.findtext('link','');title=item.findtext('title','')
            try:p=public_url(link)
            except WebError:continue
            if domains and not any(p.hostname==d or p.hostname.endswith('.'+d) for d in domains):continue
            parser=Text();parser.feed(item.findtext('description',''))
            summary=(title+' '+parser.text()+' '+link).casefold()
            if anchors and not any(word.casefold() in summary for word in anchors):continue
            results.append({'url':link,'title':title[:180],'text':parser.text()[:1200]})
        if not results:raise WebError('Поиск не нашёл подтверждённых результатов по этому запросу.')
        self.cache[key]=(time.monotonic(),results)
        while len(self.cache)>32:self.cache.popitem(last=False)
        return results

    async def read(self,url):
        public_url(url)
        cached=self.pages.get(url)
        if cached and time.monotonic()-cached[0]<120:return cached[1]
        final,raw=await self.fetch(url)
        if re.search(r'<title>[^<]*(?:captcha|access denied|just a moment)',raw,re.I):raise WebError('Сайт требует ручной проверки; обход не выполняется.')
        main=re.search(r'<main\b[^>]*>([\s\S]*?)</main>',raw,re.I)
        parser=Text();parser.feed(main.group(1) if main else raw)
        text=parser.text()
        if len(text)<80:raise WebError('Не удалось прочитать текст страницы; возможно, нужен JavaScript или вход.')
        result={'url':final,'title':urlsplit(final).hostname,'text':text[:5000]}
        self.pages[url]=(time.monotonic(),result)
        while len(self.pages)>16:self.pages.popitem(last=False)
        return result
