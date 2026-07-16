import os
import logging
from dotenv import load_dotenv
import requests

load_dotenv()
log = logging.getLogger("notifiers")

def notify_discord(title: str, body: str, url: str) -> None:
    webhook = os.getenv("DISCORD_WEBHOOK_URL")
    if not webhook:
        return
    requests.post(
        webhook,
        json={"content": f"**{title}**\n{body}\n{url}"},
        timeout=10,
    ).raise_for_status()

def notify_discord_dm(title: str, body: str, url: str) -> None:
    bot_token = os.getenv("DISCORD_BOT_TOKEN")
    user_id = os.getenv("DISCORD_USER_ID")
    if not (bot_token and user_id):
        return
    headers = {"Authorization": f"Bot {bot_token}", "Content-Type": "application/json"}
    dm = requests.post(
        "https://discord.com/api/v10/users/@me/channels",
        headers=headers,
        json={"recipient_id": user_id},
        timeout=10,
    )
    dm.raise_for_status()
    channel_id = dm.json()["id"]
    requests.post(
        f"https://discord.com/api/v10/channels/{channel_id}/messages",
        headers=headers,
        json={"content": f"**{title}**\n{body}\n{url}"},
        timeout=10,
    ).raise_for_status()

def notify_ntfy(title: str, body: str, url: str) -> None:
    topic = os.getenv("NTFY_TOPIC")
    if not topic:
        return
    server = os.getenv("NTFY_SERVER", "https://ntfy.sh")
    requests.post(
        f"{server}/{topic}",
        data=body.encode("utf-8"),
        headers={
            "Title": title.encode("utf-8"),
            "Click": url,
            "Priority": "urgent",
            "Tags": "rotating_light",
        },
        timeout=10,
    ).raise_for_status()

def notify_pushover(title: str, body: str, url: str) -> None:
    token = os.getenv("PUSHOVER_APP_TOKEN")
    user = os.getenv("PUSHOVER_USER_KEY")
    if not (token and user):
        return
    requests.post(
        "https://api.pushover.net/1/messages.json",
        data={
            "token": token,
            "user": user,
            "title": title,
            "message": body,
            "url": url,
            "url_title": "Voir le logement",
            "priority": 2,
            "retry": 30,
            "expire": 3600,
            "sound": "siren",
        },
        timeout=10,
    ).raise_for_status()

def notify_twilio_sms(title: str, body: str) -> None:
    sid = os.getenv("TWILIO_ACCOUNT_SID")
    token = os.getenv("TWILIO_AUTH_TOKEN")
    from_ = os.getenv("TWILIO_FROM_NUMBER")
    to = os.getenv("TWILIO_TO_NUMBER")
    if not all([sid, token, from_, to]):
        return
    api_url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    requests.post(
        api_url,
        data={"To": to, "From": from_, "Body": f"{title}: {body}"},
        auth=(sid, token),
        timeout=10
    ).raise_for_status()

def notify_twilio_whatsapp(title: str, body: str) -> None:
    sid = os.getenv("TWILIO_ACCOUNT_SID")
    token = os.getenv("TWILIO_AUTH_TOKEN")
    from_ = os.getenv("TWILIO_WHATSAPP_FROM")
    to = os.getenv("TWILIO_WHATSAPP_TO")
    if not all([sid, token, from_, to]):
        return
    api_url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    requests.post(
        api_url,
        data={"To": to, "From": from_, "Body": f"{title}: {body}"},
        auth=(sid, token),
        timeout=10
    ).raise_for_status()

def notify_twilio_call(title: str) -> None:
    sid = os.getenv("TWILIO_ACCOUNT_SID")
    token = os.getenv("TWILIO_AUTH_TOKEN")
    from_ = os.getenv("TWILIO_FROM_NUMBER")
    to = os.getenv("TWILIO_TO_NUMBER")
    if not all([sid, token, from_, to]):
        return
    twiml = f'<Response><Say language="fr-FR">{title}. Un logement Crous vient de se liberer.</Say></Response>'
    api_url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json"
    requests.post(
        api_url,
        data={"To": to, "From": from_, "Twiml": twiml},
        auth=(sid, token),
        timeout=10
    ).raise_for_status()

def notify_all(title: str, message: str, url: str = "", urgent: bool = False) -> None:
    for fn, args in (
        (notify_discord, (title, message, url)),
        (notify_discord_dm, (title, message, url)),
        (notify_ntfy, (title, message, url)),
        (notify_pushover, (title, message, url)),
        (notify_twilio_sms, (title, message)),
        (notify_twilio_whatsapp, (title, message)),
        (notify_twilio_call, (title,)),
    ):
        try:
            if urgent or fn != notify_twilio_call:
                fn(*args)
        except Exception as exc:
            log.error("channel %s failed: %s", fn.__name__, exc)

if __name__ == "__main__":
    import sys
    message = sys.argv[1] if len(sys.argv) > 1 else "Test notification from CLI"
    print(f"Sending test notification: {message}")
    notify_all(message, "https://example.com", urgent=True)
