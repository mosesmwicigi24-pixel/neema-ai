"""Opt-in integration against a disposable Hub and distinct disposable Neema DB.

HUB_RECEIPT_FIXTURE must be the JSON emitted by Hub's isolated seed script;
HUB_INTEGRATION_TEST=1 and HUB_INTEGRATION_URL must point at its HTTP server.
No HTTP mocks or production data. Normal CI skips this file unless opted in.
"""
import asyncio
import json
from decimal import Decimal
import os
from uuid import UUID

import pytest

from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.message import Message
from app.models.order_event import OrderEvent
from app.routers import admin
from app.services import inbox_payments as review, payment_picker as picker
from tests import test_calls_db as calls, test_security_db as security

fresh_db, world, env = security.fresh_db, calls.world, calls.env
pytestmark = [calls.pytestmark, pytest.mark.skipif(os.getenv('HUB_INTEGRATION_TEST') != '1', reason='requires an explicitly selected disposable Hub')]


@pytest.mark.parametrize('state', ['paid', 'pending', 'partial'])
def test_real_hub_lookup_and_receipt_save(env, world, monkeypatch, state):
    fixture = json.loads(os.environ['HUB_RECEIPT_FIXTURE'])
    hub_url = os.environ['HUB_INTEGRATION_URL']
    # Hard fail if accidentally directed at an ordinary public Hub.
    assert hub_url.startswith(('http://127.0.0.1:', 'http://localhost:', 'http://codex-receipt-hub:'))
    assert env.db_url.rsplit('/', 1)[-1].startswith('sectest_')
    monkeypatch.setattr(picker.settings, 'hub_api_url', hub_url)
    monkeypatch.setattr(picker.settings, 'hub_api_token', fixture['token'])
    monkeypatch.setattr(review.settings, 'hub_api_url', hub_url)
    monkeypatch.setattr(review.settings, 'hub_api_token', fixture['token'])
    item, phone = fixture['orders'][state], fixture['phone']

    async def run():
        async with env.maker() as db:
            chat = Conversation(channel='whatsapp', wa_id=phone[1:], external_id=phone[1:])
            db.add(chat)
            await db.flush()
            claim = Message(conversation_id=chat.id, channel='whatsapp', external_id=phone[1:], direction='inbound', sender='user', text='I paid yesterday')
            db.add_all([claim, OrderEvent(id='cross-service-' + state, wa_id=phone[1:], channel='whatsapp', hub_order_id=item['id'], hub_order_number=item['number'], hub_payment_status='pending')])
            await db.commit()
            agent = await db.get(Agent, UUID(world['ann']))
            result = await admin.payment_transactions(claim.id, admin.PaymentLookupRequest(receipt=item['receipt'].lower()), db, agent)
            assert result['state'] == 'receipt_matched'
            assert result['orders'][0]['id'] == item['id']
            assert (await picker.lookup(phone, receipt=item['receipt'][4:]))['state'] == 'receipt_unmatched'
            match, = await review._claims(db, claim.id)
            assert await review.link_claim(db, claim.id, item['id'], agent.id, from_picker=True, receipt=item['receipt'], link_version=match.get('link_version'))
            assert not await review.link_claim(db, claim.id, item['id'], agent.id, from_picker=True, receipt=item['receipt'], link_version=match.get('link_version'))
            saved = await db.get(Message, claim.id)
            assert saved.raw_meta['staff_payment_link']['payment_id'] == item['payment_id']
            rows = (await review.payment_page(db, None, None, True))['items']
            row = next(row for row in rows if any(str(claim.id) == str(r.get('claim_id')) for r in row.get('reports', [])) or row.get('claim_id') == str(claim.id))
            if state == 'paid':
                assert row.get('order') == item['number']
                paid_rows = [r for r in rows if r.get('order') == item['number']]
                assert len(paid_rows) == 1
                assert sum(str(report.get('claim_id')) == str(claim.id) for report in paid_rows[0]['reports']) == 1
            else:
                assert not row.get('order')
                assert row.get('review_state') in {'awaiting', 'partial'}
                if state == 'partial':
                    assert Decimal(str(row.get('balance'))) == Decimal('700')
    asyncio.run(run())
