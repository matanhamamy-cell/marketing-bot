from __future__ import annotations

import os
import re
import sys
import time
import requests
from datetime import datetime, timedelta, timezone

MONDAY_API_TOKEN = os.environ['MONDAY_API_TOKEN']
SCHOOLER_CLIENT_ID = os.environ.get('SCHOOLER_CLIENT_ID', '')
SCHOOLER_CLIENT_SECRET = os.environ.get('SCHOOLER_CLIENT_SECRET', '')
SCHOOLER_USER_ID = os.environ.get('SCHOOLER_USER_ID', '')
SCHOOLER_USER_SECRET = os.environ.get('SCHOOLER_USER_SECRET', '')
TG_TOKEN = os.environ.get('TG_TOKEN', '')
TG_CHAT_ID = os.environ.get('TG_CHAT_ID', '')
SALES_BOT_TOKEN = os.environ.get('SALES_BOT_TOKEN', '')
SALES_CHAT_ID = os.environ.get('SALES_CHAT_ID', '')

# Deals boards: 2026 + "בורד עסקאות 2027" (from 1.1.2027 the closing desk creates deals there; same column ids).
MONDAY_BOARD_IDS = ['1722246362', '5108795414']
SCHOOLER_BASE = 'https://api.schooler.biz'
GREEN_BASE = 'https://api.green-api.com'
STATE_FILE = 'data/.new-student-last-check'

# GREEN API instance per salesperson — each agent receives the alert on their own WhatsApp
SALES_AGENTS = {
    'אושרי דסטה': {'instance_id': '7103193002', 'token': '79b12afa3286491f9b3ef61723f4bfbf501e7b79b3654cfa84', 'self_chat_id': '972523733014@c.us'},
    'אופק ביטון':  {'instance_id': '7103363572', 'token': '80829464b03e4ca6bd51b1fe2296ec503e4ff131804a4dc1b4', 'self_chat_id': '972533783654@c.us'},
    'יוסף טהרני':  {'instance_id': '7103411404', 'token': 'b7b7f8ee783b4efc977c2a1136fe545e5339720e4f0d4eb996', 'self_chat_id': '972523733269@c.us'},
    'יובל סידיס':  {'instance_id': '7103363573', 'token': '2b06d8cf55cb4f2e8878bf99e4373ef1d8bb7ff8ae33417b8b', 'self_chat_id': '972523734216@c.us'},
    'נציג 2':       {'instance_id': '7103363573', 'token': '2b06d8cf55cb4f2e8878bf99e4373ef1d8bb7ff8ae33417b8b', 'self_chat_id': '972523734216@c.us'},
}


def get_monday_new_items(since: datetime) -> list:
    query = """
    query($board_ids: [ID!]) {
        boards(ids: $board_ids) {
            items_page(limit: 100, query_params: {order_by: [{column_id: "__creation_log__", direction: desc}]}) {
                items {
                    id
                    created_at
                    column_values(ids: ["text__1", "phone__1", "email__1", "color_mkxsr8f9"]) {
                        id
                        text
                    }
                }
            }
        }
    }
    """
    resp = requests.post(
        'https://api.monday.com/v2',
        headers={'Authorization': MONDAY_API_TOKEN, 'Content-Type': 'application/json'},
        json={'query': query, 'variables': {'board_ids': MONDAY_BOARD_IDS}},
        timeout=30,
    )
    resp.raise_for_status()
    items = [it for b in resp.json()['data']['boards'] for it in b['items_page']['items']]

    new_items = []
    for item in items:
        created_at = datetime.fromisoformat(item['created_at'].replace('Z', '+00:00'))
        if created_at > since:
            new_items.append(item)
    return new_items


def get_monday_item(item_id: str) -> dict | None:
    query = """
    query($item_id: [ID!]) {
        items(ids: $item_id) {
            id
            created_at
            column_values(ids: ["text__1", "phone__1", "email__1", "color_mkxsr8f9"]) {
                id
                text
            }
        }
    }
    """
    resp = requests.post(
        'https://api.monday.com/v2',
        headers={'Authorization': MONDAY_API_TOKEN, 'Content-Type': 'application/json'},
        json={'query': query, 'variables': {'item_id': [str(item_id)]}},
        timeout=30,
    )
    resp.raise_for_status()
    items = resp.json()['data']['items']
    return items[0] if items else None


def extract_columns(item: dict) -> tuple[str | None, str | None, str | None, str | None]:
    name = phone = agent = email = None
    for col in item['column_values']:
        if col['id'] == 'text__1':
            name = col['text'] or None
        elif col['id'] == 'phone__1':
            raw = col['text'] or ''
            phone = re.sub(r'[^\d+]', '', raw) or None
        elif col['id'] == 'email__1':
            email = col['text'] or None
        elif col['id'] == 'color_mkxsr8f9':
            agent = col['text'] or None
    return name, phone, email, agent


def format_phone_for_whatsapp(phone: str) -> str:
    # Israeli number: 05XXXXXXXX → 9725XXXXXXXX@c.us
    digits = re.sub(r'[^\d]', '', phone)
    if digits.startswith('0'):
        digits = '972' + digits[1:]
    elif not digits.startswith('972'):
        digits = '972' + digits
    return f'{digits}@c.us'


def get_schooler_token() -> str:
    resp = requests.post(
        f'{SCHOOLER_BASE}/oauth/token',
        json={
            'grant_type': 'password',
            'client_id': SCHOOLER_CLIENT_ID,
            'client_secret': SCHOOLER_CLIENT_SECRET,
            'user_id': SCHOOLER_USER_ID,
            'user_secret': SCHOOLER_USER_SECRET,
        },
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()['access_token']


def search_student(token: str, phone: str, retries: int = 3, delay: int = 30) -> str | None:
    """Returns unique_link for the student if found, else None. Retries if not found yet."""
    for attempt in range(retries):
        resp = requests.get(
            f'{SCHOOLER_BASE}/api/v1/students/search',
            headers={'Authorization': f'Bearer {token}'},
            params={'phone': phone},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json().get('data', [])
        if data:
            schools = data[0].get('schools', [])
            if schools:
                return schools[0].get('unique_link') or None
        if attempt < retries - 1:
            print(f"  Not found yet, retrying in {delay}s... ({attempt + 1}/{retries - 1})")
            time.sleep(delay)
    return None


def send_telegram_not_in_schooler(student_name: str, phone: str, agent_name: str) -> None:
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    message = f"⚠️ תלמיד חדש נרשם אבל לא נמצא בסקולר!\n*{student_name}* ({phone}) | {agent_name}\nבדוק ידנית."
    requests.post(
        f'https://api.telegram.org/bot{TG_TOKEN}/sendMessage',
        json={'chat_id': TG_CHAT_ID, 'text': message, 'parse_mode': 'Markdown'},
        timeout=15,
    )


def send_whatsapp(instance_id: str, token: str, self_chat_id: str, student_name: str, link: str) -> None:
    message = f"לינק ישיר לפורטל {student_name}:\n{link}"
    resp = requests.post(
        f'{GREEN_BASE}/waInstance{instance_id}/sendMessage/{token}',
        json={'chatId': self_chat_id, 'message': message},
        timeout=15,
    )
    resp.raise_for_status()


def send_telegram(student_name: str) -> None:
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    message = f"תלמיד חדש נכנס ✅\n*{student_name}*"
    requests.post(
        f'https://api.telegram.org/bot{TG_TOKEN}/sendMessage',
        json={'chat_id': TG_CHAT_ID, 'text': message, 'parse_mode': 'Markdown'},
        timeout=15,
    )


def send_team_alert(student_name: str, phone: str, email: str | None, link: str | None) -> None:
    if not SALES_BOT_TOKEN or not SALES_CHAT_ID:
        return
    text = (
        f"תלמיד חדש נכנס✅📲\n"
        f"\n"
        f"פרטים אישיים:\n"
        f"שם מלא:  {student_name}\n"
        f"מייל:  {email or '—'}\n"
        f"מספר טלפון: {phone}\n"
    )
    if link:
        text += f"\nלינק ישיר לפורטל:  {link}"
    requests.post(
        f'https://api.telegram.org/bot{SALES_BOT_TOKEN}/sendMessage',
        json={'chat_id': SALES_CHAT_ID, 'text': text},
        timeout=15,
    )


LOOKBACK_MARGIN = timedelta(minutes=3)
MAX_REMEMBERED_IDS = 200


def load_state() -> tuple[datetime, set[str], bool]:
    """Returns (last_check, processed_item_ids, has_id_history)."""
    last_check = datetime.now(timezone.utc) - timedelta(minutes=10)
    processed: set[str] = set()
    has_id_history = False

    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            lines = [l.strip() for l in f.read().splitlines() if l.strip()]
        if lines:
            last_check = datetime.fromisoformat(lines[0])
            if len(lines) > 1 and lines[1] == 'v2':
                has_id_history = True
                processed = set(lines[2:])

    lookback = os.environ.get('LOOKBACK_HOURS', '').strip()
    if lookback:
        last_check = datetime.now(timezone.utc) - timedelta(hours=float(lookback))
    return last_check, processed, has_id_history


def save_state(ts: datetime, processed: set[str]) -> None:
    recent = sorted(processed, key=lambda x: (len(x), x))[-MAX_REMEMBERED_IDS:]
    with open(STATE_FILE, 'w') as f:
        f.write('\n'.join([ts.isoformat(), 'v2', *recent]) + '\n')


def main() -> None:
    last_check, processed_ids, has_id_history = load_state()
    now = datetime.now(timezone.utc)
    manual = bool(os.environ.get('LOOKBACK_HOURS', '').strip())

    # Monday's created_at is truncated to whole seconds, and the checkpoint is
    # a sub-second timestamp — an item created in the same second as the
    # previous run's checkpoint reads as "older" than it and was lost forever.
    # Re-scan a short window and dedupe by item id instead. Skip the margin the
    # first time (no id history yet) so already-alerted items aren't re-sent.
    since = last_check - (LOOKBACK_MARGIN if has_id_history else timedelta(0))

    print(f"Checking for new students since {since.isoformat()}")

    new_items = get_monday_new_items(since=since)
    if not manual:
        new_items = [i for i in new_items if i['id'] not in processed_ids]
    if not new_items:
        print("No new items.")
        save_state(now, processed_ids)
        return

    schooler_token = None
    if SCHOOLER_CLIENT_ID:
        print(f"Found {len(new_items)} new item(s). Getting Schooler token...")
        try:
            schooler_token = get_schooler_token()
        except requests.exceptions.RequestException as e:
            print(f"Schooler auth failed, sending without link: {e}")
    else:
        print(f"Found {len(new_items)} new item(s). Schooler not configured — sending without link.")

    errors = []
    for item in new_items:
        item_id = item['id']
        name, phone, email, agent = extract_columns(item)

        # Monday sometimes hasn't finished populating columns yet on a
        # just-created item (race with the upstream Make.com automation) —
        # give it a moment and re-fetch this one item before giving up.
        retries = 3
        for attempt in range(retries):
            if name and phone:
                break
            if attempt < retries - 1:
                print(f"Item {item_id}: missing name or phone, retrying in 10s...")
                time.sleep(10)
                refreshed = get_monday_item(item_id)
                if refreshed:
                    name, phone, email, agent = extract_columns(refreshed)

        if not name or not phone:
            msg = f"Item {item_id}: missing name or phone after retries"
            print(msg); errors.append(msg); continue

        print(f"Processing: {name} ({phone})")

        link = None
        if schooler_token:
            link = search_student(schooler_token, phone)
            if not link:
                print(f"{name}: not found in Schooler after retries")

        send_team_alert(name, phone, email, link)
        send_telegram(name)
        print(f"Alerts sent for {name}")
        processed_ids.add(item_id)

    save_state(now, processed_ids)

    if errors:
        print(f"\n{len(errors)} error(s):")
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)


if __name__ == '__main__':
    main()
