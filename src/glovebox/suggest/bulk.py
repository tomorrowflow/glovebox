"""Which mail senders are likely newsletters or no-reply addresses (GLB-2.11).

A sender on no card is hidden from the plan by default when its **address alone** matches one of
the rules below. Nothing else is read for it: not a subject, a body, a display name or a header
such as `List-Unsubscribe`, so a rule can only be as good as the address. A rule is a guess, and
a person can have such an address (`news@family.example`), which is why `--include-bulk` lists
the hidden senders again, marked with the rule that caught them.
"""

import re

NO_REPLY = "no-reply address"
SYSTEM_ADDRESS = "system or list address"
BULK_DOMAIN = "bulk-mail domain"
BULK_SUBDOMAIN = "bulk-mail subdomain"

# The local part with the dots, hyphens and underscores taken out starts with one of these:
# `noreply`, `no-reply`, `do.not.reply`, `donotreply+8841`.
_NO_REPLY = re.compile(r"(?:no|donot)reply")
# The local part before a `+tag` is one of these words, alone or followed by a hyphen, an
# underscore or a digit and anything after it: `bounces-4f9a`, `news-weekly`, `bounce_77`. A dot
# does not continue it, so `news.hansen` is a person.
_SYSTEM = re.compile(
    r"(?:bounces?|newsletters?|notifications?|notify|news|alerts?|mailer-daemon|mailer|postmaster)"
    r"(?:[-_0-9].*)?"
)
# Services that send mail for others: the domain itself and any subdomain of it.
BULK_DOMAINS = (
    "amazonses.com",
    "createsend.com",
    "mailchimp.com",
    "mailgun.org",
    "mailjet.com",
    "mandrillapp.com",
    "mcsv.net",
    "rsgsv.net",
    "sendgrid.net",
    "sparkpostmail.com",
)
# The first label of a host of three labels or more, `news.club.example`: the sender's own
# subdomain for its mailings. A domain of two labels has none.
BULK_SUBDOMAIN_LABELS = frozenset(
    {
        "bounce",
        "bounces",
        "mailing",
        "marketing",
        "news",
        "newsletter",
        "newsletters",
        "notifications",
    }
)


def bulk_rule(address: str) -> str | None:
    """The rule that marks `address` as likely bulk (one of the constants above), or None."""
    local, _, host = address.casefold().rpartition("@")
    if _NO_REPLY.match(re.sub(r"[.\-_]", "", local)):
        return NO_REPLY
    if _SYSTEM.fullmatch(local.partition("+")[0]):
        return SYSTEM_ADDRESS
    if any(host == domain or host.endswith(f".{domain}") for domain in BULK_DOMAINS):
        return BULK_DOMAIN
    labels = host.split(".")
    if len(labels) >= 3 and labels[0] in BULK_SUBDOMAIN_LABELS:
        return BULK_SUBDOMAIN
    return None
