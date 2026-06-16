from __future__ import annotations

import os
import json
import unicodedata
from dataclasses import dataclass, field
from email.utils import parseaddr
from pathlib import Path

from app.models.preference_source import PreferenceSource


ROOT = Path(__file__).resolve().parents[2]
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
DEFAULT_HEADERS = ["From", "Sender", "Subject", "Date", "List-ID", "List-Unsubscribe"]
DEFAULT_LABEL_IDS = ["CATEGORY_PROMOTIONS", "CATEGORY_UPDATES", "CATEGORY_FORUMS"]
GMAIL_CATEGORY_QUERIES = ["promotions", "updates", "forums"]
NEWSLETTER_QUERY_TERMS = [
    "abo",
    "abonnement",
    "newsletter",
    "anmeldung",
    "anmelden",
    "angebot",
    "angebote",
    "bestaetige",
    "bestaetigen",
    "bestatige",
    "bestatigen",
    "briefing",
    "deal",
    "deals",
    "discount",
    "ferienhaus",
    "gutschein",
    "opt-in",
    "promo",
    "promotion",
    "rabatt",
    "rabatte",
    "reise",
    "reisen",
    "reisetipps",
    "sale",
    "urlaub",
    "willkommen",
    "werbung",
]
NEWSLETTER_SIGNAL_TERMS = [
    "abo",
    "abonnement",
    "abmelden",
    "anmeldung",
    "anmelden",
    "angebot",
    "angebote",
    "bestaetige",
    "bestaetigen",
    "bestatige",
    "bestatigen",
    "briefing",
    "deal",
    "deals",
    "discount",
    "ferienhaus",
    "gutschein",
    "newsletter",
    "opt-in",
    "promo",
    "promotion",
    "rabatt",
    "rabatte",
    "reise",
    "reisen",
    "reisetipps",
    "sale",
    "unsubscribe",
    "urlaub",
    "willkommen",
    "werbung",
]


class GmailIntegrationError(RuntimeError):
    pass


@dataclass(slots=True)
class GmailNewsletterMessage:
    sender: str
    subject: str
    date: str
    snippet: str
    labels: list[str] = field(default_factory=list)
    list_id: str = ""
    has_unsubscribe: bool = False

    def to_preference_text(self) -> str:
        parts = [
            "Newsletter email",
            f"From: {self.sender}",
            f"Subject: {self.subject}",
            f"Date: {self.date}",
            f"Labels: {', '.join(self.labels)}",
        ]
        if self.list_id:
            parts.append(f"List-ID: {self.list_id}")
        if self.has_unsubscribe:
            parts.append("List-Unsubscribe: present")
        if self.snippet:
            parts.append(f"Snippet: {self.snippet}")
        return "\n".join(parts)


def gmail_is_configured() -> bool:
    return _credentials_file().exists()


def gmail_credentials_path() -> Path:
    return _credentials_file()


def get_gmail_account_email(user_id: str) -> str:
    service = _build_gmail_service(user_id)
    try:
        profile = service.users().getProfile(userId="me").execute()
    except Exception as exc:
        if not _is_invalid_grant_error(exc):
            raise
        _delete_file(_token_path(user_id))
        service = _build_gmail_service(user_id)
        profile = service.users().getProfile(userId="me").execute()
    return str(profile.get("emailAddress", ""))


def save_gmail_credentials_file(raw_bytes: bytes) -> Path:
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GmailIntegrationError("Die hochgeladene Datei ist keine gueltige OAuth-JSON-Datei.") from exc

    if not isinstance(data, dict) or "installed" not in data:
        raise GmailIntegrationError(
            "Die OAuth-JSON-Datei muss ein `Desktop app` OAuth-Client sein "
            "und einen `installed` Client enthalten. Web-Clients verursachen lokal oft "
            "`redirect_uri_mismatch`."
        )

    credentials_file = _credentials_file()
    credentials_file.parent.mkdir(parents=True, exist_ok=True)
    credentials_file.write_bytes(raw_bytes)
    return credentials_file


def build_gmail_preference_source(
    user_id: str,
    *,
    max_messages: int = 25,
    lookback_days: int = 180,
) -> tuple[list[PreferenceSource], list[GmailNewsletterMessage]]:
    messages = fetch_gmail_newsletter_messages(
        user_id=user_id,
        max_messages=max_messages,
        lookback_days=lookback_days,
    )
    if not messages:
        return [], []

    source_text = _build_source_text(messages)
    source = PreferenceSource(
        source_type="email_newsletter",
        name=f"gmail_newsletters_last_{lookback_days}_days",
        text=source_text,
    )
    return [source], messages


def fetch_gmail_newsletter_messages(
    user_id: str,
    *,
    max_messages: int = 25,
    lookback_days: int = 180,
) -> list[GmailNewsletterMessage]:
    service = _build_gmail_service(user_id)
    max_messages = max(1, min(int(max_messages), 100))
    lookback_days = max(1, min(int(lookback_days), 3650))

    query = f"newer_than:{lookback_days}d"
    labels = _label_ids()
    candidate_scan_limit = max(50, min(500, max_messages * 8))
    message_ids = _list_candidate_message_ids(
        service,
        query=query,
        label_ids=labels,
        max_messages=candidate_scan_limit,
    )

    messages: list[GmailNewsletterMessage] = []
    for message_id in message_ids:
        try:
            raw_message = (
                service.users()
                .messages()
                .get(
                    userId="me",
                    id=message_id,
                    format="metadata",
                    metadataHeaders=DEFAULT_HEADERS,
                )
                .execute()
            )
        except Exception as exc:
            if not _is_invalid_grant_error(exc):
                raise
            _delete_file(_token_path(user_id))
            service = _build_gmail_service(user_id)
            raw_message = (
                service.users()
                .messages()
                .get(
                    userId="me",
                    id=message_id,
                    format="metadata",
                    metadataHeaders=DEFAULT_HEADERS,
                )
                .execute()
            )
        parsed = _parse_message(raw_message)
        if parsed and _is_newsletter_like(parsed, labels):
            messages.append(parsed)
        if len(messages) >= max_messages:
            break
    return messages


def _build_gmail_service(user_id: str):
    clients = _google_clients()
    credentials = _load_or_authorize_credentials(user_id, clients)
    return clients["build"]("gmail", "v1", credentials=credentials)


def _google_clients() -> dict:
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise GmailIntegrationError(
            "Gmail-Abhaengigkeiten fehlen. Installiere sie mit `pip install -r requirements.txt`."
        ) from exc

    return {
        "Request": Request,
        "Credentials": Credentials,
        "InstalledAppFlow": InstalledAppFlow,
        "build": build,
    }


def _load_or_authorize_credentials(user_id: str, clients: dict):
    credentials_file = _credentials_file()
    if not credentials_file.exists():
        raise GmailIntegrationError(
            f"Gmail OAuth-Credentials fehlen: {credentials_file}. "
            "Lege dort die OAuth-Client-Datei aus der Google Cloud Console ab."
        )

    token_path = _token_path(user_id)
    credentials = None
    if token_path.exists():
        try:
            credentials = clients["Credentials"].from_authorized_user_file(str(token_path), [GMAIL_READONLY_SCOPE])
        except Exception:
            _delete_file(token_path)
            credentials = None

    if credentials and credentials.valid:
        return credentials

    if credentials and credentials.expired and credentials.refresh_token:
        try:
            credentials.refresh(clients["Request"]())
        except Exception:
            _delete_file(token_path)
            flow = clients["InstalledAppFlow"].from_client_secrets_file(
                str(credentials_file),
                [GMAIL_READONLY_SCOPE],
            )
            try:
                credentials = flow.run_local_server(port=_oauth_port(), open_browser=True)
            except Exception as flow_exc:
                raise GmailIntegrationError(
                    "Das Gmail-Token war abgelaufen oder widerrufen. "
                    "Ein neuer OAuth-Login konnte nicht abgeschlossen werden."
                ) from flow_exc
    else:
        flow = clients["InstalledAppFlow"].from_client_secrets_file(
            str(credentials_file),
            [GMAIL_READONLY_SCOPE],
        )
        credentials = flow.run_local_server(port=_oauth_port(), open_browser=True)

    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(credentials.to_json(), encoding="utf-8")
    return credentials


def _list_candidate_message_ids(service, *, query: str, label_ids: list[str], max_messages: int) -> list[str]:
    seen: set[str] = set()
    ids: list[str] = []

    for search_query, label_id in _candidate_searches(query, label_ids):
        page_token = None
        while len(ids) < max_messages:
            request = service.users().messages().list(
                userId="me",
                q=search_query,
                labelIds=[label_id] if label_id else None,
                maxResults=min(100, max_messages - len(ids)),
                pageToken=page_token,
                includeSpamTrash=False,
            )
            result = request.execute()
            for message in result.get("messages", []):
                message_id = message.get("id")
                if not message_id or message_id in seen:
                    continue
                seen.add(message_id)
                ids.append(message_id)
            page_token = result.get("nextPageToken")
            if not page_token:
                break
        if len(ids) >= max_messages:
            break

    return ids


def _candidate_searches(base_query: str, label_ids: list[str]) -> list[tuple[str, str | None]]:
    searches: list[tuple[str, str | None]] = []
    for category in GMAIL_CATEGORY_QUERIES:
        searches.append((f"{base_query} category:{category}", None))
    for term in NEWSLETTER_QUERY_TERMS:
        searches.append((f"{base_query} {term}", None))
    for label_id in label_ids:
        searches.append((base_query, label_id))
    searches.append((base_query, None))
    return searches or [(base_query, None)]


def _parse_message(message: dict) -> GmailNewsletterMessage | None:
    payload = message.get("payload", {}) or {}
    headers = _headers_by_name(payload.get("headers", []))
    subject = _clean_header(headers.get("subject", ""))
    sender = _display_sender(headers.get("from") or headers.get("sender") or "")
    snippet = _clean_snippet(message.get("snippet", ""))
    labels = [str(label) for label in message.get("labelIds", [])]
    list_id = _clean_header(headers.get("list-id", ""))
    has_unsubscribe = bool(headers.get("list-unsubscribe"))

    if not subject and not sender and not snippet:
        return None

    return GmailNewsletterMessage(
        sender=sender or "unknown sender",
        subject=subject or "(no subject)",
        date=_clean_header(headers.get("date", "")),
        snippet=snippet,
        labels=labels,
        list_id=list_id,
        has_unsubscribe=has_unsubscribe,
    )


def _headers_by_name(headers: list[dict]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for header in headers:
        name = str(header.get("name", "")).strip().lower()
        value = str(header.get("value", "")).strip()
        if name and value:
            parsed[name] = value
    return parsed


def _is_newsletter_like(message: GmailNewsletterMessage, configured_label_ids: list[str] | None = None) -> bool:
    if message.list_id or message.has_unsubscribe:
        return True
    labels = set(message.labels)
    if labels.intersection(DEFAULT_LABEL_IDS) or labels.intersection(configured_label_ids or []):
        return True
    searchable_text = _normalize_text(f"{message.sender} {message.subject} {message.snippet}")
    return any(_normalize_text(term) in searchable_text for term in NEWSLETTER_SIGNAL_TERMS)


def _build_source_text(messages: list[GmailNewsletterMessage]) -> str:
    chunks = [
        "Gmail newsletter preference signals.",
        "Only sender metadata, subjects, labels, List-ID presence, and snippets are included.",
        "Do not infer sensitive traits. Use these emails only as weak interest signals.",
        "",
    ]
    for message in messages:
        chunks.append(message.to_preference_text())
        chunks.append("")
    return "\n---\n".join(chunks)[:30000]


def _display_sender(value: str) -> str:
    name, address = parseaddr(value)
    domain = address.split("@")[-1].lower() if "@" in address else ""
    cleaned_name = _clean_header(name)
    if cleaned_name and domain:
        return f"{cleaned_name} ({domain})"
    if domain:
        return domain
    return _clean_header(value)


def _clean_header(value: str) -> str:
    return " ".join(str(value).replace("\r", " ").replace("\n", " ").split())[:500]


def _clean_snippet(value: str) -> str:
    return " ".join(str(value).replace("\r", " ").replace("\n", " ").split())[:700]


def _credentials_file() -> Path:
    return _resolve_path(os.getenv("GMAIL_CREDENTIALS_FILE", "data/gmail_credentials.json"))


def _token_path(user_id: str) -> Path:
    token_dir = _resolve_path(os.getenv("GMAIL_TOKEN_DIR", "data/gmail_tokens"))
    return token_dir / f"{_safe_user_id(user_id)}.json"


def _resolve_path(value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return ROOT / path


def _delete_file(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _is_invalid_grant_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return "invalid_grant" in text or "token has been expired or revoked" in text


def _safe_user_id(user_id: str) -> str:
    return "".join(char for char in user_id if char.isalnum() or char in ("-", "_")).strip() or "demo_user_1"


def _oauth_port() -> int:
    raw_port = os.getenv("GMAIL_OAUTH_PORT", "0").strip()
    return int(raw_port) if raw_port.isdigit() else 0


def _label_ids() -> list[str]:
    raw_value = os.getenv("GMAIL_LABEL_IDS", ",".join(DEFAULT_LABEL_IDS))
    return [label.strip() for label in raw_value.split(",") if label.strip()]


def _normalize_text(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value).lower())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return " ".join(text.split())
