"""Normalize operator-imported email for Morning Collections."""

import hashlib
import json
from datetime import UTC, datetime
from email import policy
from email.errors import MessageError
from email.parser import BytesParser
from html.parser import HTMLParser

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

MAX_FILE_BYTES = 1024 * 1024
MAX_BODY_CHARS = 10000
SOURCE_PREFIX = "MAIL-IMPORT-"
SENDER_PATTERN = r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$"


class ImportedEmail(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    sender_email: str = Field(max_length=254, pattern=SENDER_PATTERN)
    subject: str = Field(default="", max_length=300)
    body: str = Field(min_length=1, max_length=MAX_BODY_CHARS)
    internet_message_id: str | None = Field(default=None, max_length=500)
    sent_at: AwareDatetime | None = None


class MailText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = []

    def handle_starttag(self, tag, _attrs):
        if tag in {"script", "style", "head"}:
            self.hidden.append(tag)
        elif not self.hidden and tag in {"br", "p", "div", "li", "tr", "blockquote"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()
        elif not self.hidden and tag in {"p", "div", "li", "td", "tr", "blockquote"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def parse_eml(content):
    """Read the primary text body and headers. Attachments are excluded."""
    if not content:
        raise ValueError("The email file is empty.")
    try:
        message = BytesParser(policy=policy.default).parsebytes(content)
        addresses = getattr(message["From"], "addresses", ())
        if len(addresses) != 1:
            raise ValueError("The file needs one From address. You can paste the email instead.")
        part = message.get_body(preferencelist=("plain", "html"))
        text = part.get_content(errors="replace") if part else ""
        if part and part.get_content_subtype() == "html":
            parser = MailText()
            parser.feed(text)
            parser.close()
            text = "".join(parser.parts)
        text = text.replace("\x00", "").strip()
        if not text:
            raise ValueError("The email has no readable message text.")
        if len(text) > MAX_BODY_CHARS:
            raise ValueError(
                "The email body exceeds 10,000 characters. Paste the relevant portion instead."
            )
        sent = getattr(message["Date"], "datetime", None)
        return ImportedEmail(
            sender_email=addresses[0].addr_spec,
            subject=str(message["Subject"] or ""),
            body=text,
            internet_message_id=str(message["Message-ID"]) if message["Message-ID"] else None,
            sent_at=sent if sent and sent.utcoffset() is not None else None,
        )
    except (MessageError, LookupError, RecursionError, TypeError, ValidationError) as exc:
        raise ValueError(
            "The email headers or text could not be read. You can paste the email instead."
        ) from exc


def for_run(items):
    """Return unique messages. File headers are evidence, and intake time is server-owned."""
    normalized = {}
    received_at = datetime.now(UTC).isoformat()
    for item in items:
        identity = [item.sender_email.casefold()]
        identity.extend(
            [item.internet_message_id] if item.internet_message_id else [item.subject, item.body]
        )
        encoded_identity = json.dumps(identity, ensure_ascii=False).encode()
        source_id = SOURCE_PREFIX + hashlib.sha256(encoded_identity).hexdigest()[:24]
        normalized.setdefault(
            source_id,
            {
                "source_id": source_id,
                "sender_email": item.sender_email,
                "subject": item.subject,
                "body": item.body,
                "received_at": received_at,
                "source_sent_at": item.sent_at.isoformat() if item.sent_at else None,
            },
        )
    return list(normalized.values())
