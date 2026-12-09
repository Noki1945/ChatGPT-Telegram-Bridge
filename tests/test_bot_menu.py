import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from pathlib import Path
from bridge.bot_menu import ACTIONS, COMMANDS, PAGES, PAGE_COMMANDS, page, callback_message
from bridge.commands import parse_command


def test_menu_pages_and_cloud_data_stay_identical():
    source=(Path(__file__).resolve().parents[1]/'cloud/src/bot_menu.mjs').read_text('utf-8')
    data=json.loads(source.split('export const DATA = ',1)[1].split(';\n',1)[0])
    assert data==json.loads(json.dumps(dict(COMMANDS=COMMANDS,PAGES=PAGES,ACTIONS=ACTIONS,PAGE_COMMANDS=PAGE_COMMANDS)))
    for name in PAGE_COMMANDS:
        assert parse_command('/'+name)==(name,'')
        text,markup=page(name)
        assert text and '?'*4 not in text
        for row in markup['inline_keyboard']:
            for button in row:
                assert len(button['callback_data'].encode())<=64
                assert button['callback_data'][3:] in ACTIONS
    assert parse_command('/0')==('0','')
    assert parse_command('/123')==('123','')
    assert parse_command('/g')==('g','')


def test_callback_cannot_reuse_another_users_private_message_or_group():
    q={'data':'ui:account','from':{'id':7},'message':{'message_id':1,'chat':{'id':7,'type':'private'}}}
    assert callback_message(q)['text']=='/account'
    assert callback_message(dict(q,data='ui:model:2'))['text']=='/m 2'
    for data in ('ui:model:0','ui:model:2 /0','ui:unknown','/0'): assert callback_message(dict(q,data=data)) is None
    assert callback_message(dict(q,**{'from':{'id':8}})) is None
    assert callback_message(dict(q,message={'message_id':1,'chat':{'id':-10,'type':'supergroup'}})) is None


@pytest.mark.asyncio
async def test_standalone_navigation_needs_no_model_and_has_no_group_keyboard():
    from bridge.bot import BridgeBot
    bot=BridgeBot.__new__(BridgeBot)
    bot.store=SimpleNamespace(get=lambda key:7 if key=='user_id' else None)
    bot.auth=SimpleNamespace(active=lambda:None)
    bot.allowed=lambda message:True
    bot.send=AsyncMock()
    message={'message_id':1,'chat':{'id':7,'type':'private'},'from':{'id':7},'text':'/account'}
    await bot.handle([message])
    assert bot.send.call_args.kwargs['markup']['inline_keyboard']
    bot.send.reset_mock()
    await bot.handle([dict(message,chat={'id':-10,'type':'supergroup'})])
    assert not bot.send.call_args.kwargs.get('markup')
