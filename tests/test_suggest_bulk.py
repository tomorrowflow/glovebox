"""The address-only rules that hide likely newsletters and no-reply senders from the plan
(GLB-2.11, `docs/contact-labels.md`, "Mail senders on no card"). A rule reads an address and
nothing else: the tests give it nothing more. Every address is fictional.
"""

import pytest

from glovebox.suggest import bulk, imap, mail, o365


@pytest.mark.parametrize(
    ("address", "rule"),
    [
        ("noreply@shop.example", bulk.NO_REPLY),
        ("no-reply@shop.example", bulk.NO_REPLY),
        ("no_reply@shop.example", bulk.NO_REPLY),
        ("do-not-reply@shop.example", bulk.NO_REPLY),
        ("do.not.reply@shop.example", bulk.NO_REPLY),
        ("donotreply+8841@shop.example", bulk.NO_REPLY),
        ("NoReply@Shop.Example", bulk.NO_REPLY),
        ("newsletter@club.example", bulk.SYSTEM_ADDRESS),
        ("newsletters@club.example", bulk.SYSTEM_ADDRESS),
        ("news@club.example", bulk.SYSTEM_ADDRESS),
        ("news-weekly@club.example", bulk.SYSTEM_ADDRESS),
        ("notifications@club.example", bulk.SYSTEM_ADDRESS),
        ("notify@club.example", bulk.SYSTEM_ADDRESS),
        ("alerts@club.example", bulk.SYSTEM_ADDRESS),
        ("mailer-daemon@club.example", bulk.SYSTEM_ADDRESS),
        ("postmaster@club.example", bulk.SYSTEM_ADDRESS),
        ("bounce+4f9a@club.example", bulk.SYSTEM_ADDRESS),
        ("bounces-4f9a@club.example", bulk.SYSTEM_ADDRESS),
        ("bounce_77@club.example", bulk.SYSTEM_ADDRESS),
        ("anna@mail.mcsv.net", bulk.BULK_DOMAIN),
        ("anna@eu-west-1.amazonses.com", bulk.BULK_DOMAIN),
        ("anna@sendgrid.net", bulk.BULK_DOMAIN),
        ("anna@news.club.example", bulk.BULK_SUBDOMAIN),
        ("anna@newsletter.club.example", bulk.BULK_SUBDOMAIN),
        ("anna@marketing.club.example", bulk.BULK_SUBDOMAIN),
    ],
)
def test_a_documented_rule_marks_an_address_as_likely_bulk(address: str, rule: str) -> None:
    assert bulk.bulk_rule(address) == rule


@pytest.mark.parametrize(
    "address",
    [
        "anna@club.example",
        "anna.noel@club.example",
        "info@club.example",
        "support@club.example",
        "news.hansen@club.example",  # a person: the rule takes a word and a separator only
        "newsom@club.example",
        "reply@club.example",
        "noelle@club.example",
        "anna@news.example",  # `news.example` is a domain of two labels: no subdomain
        "anna@mailchimp.example",
        "anna@club.example.net",
        "anna@notamcsv.net",  # a bulk domain is the whole domain or a subdomain of it
    ],
)
def test_an_address_no_rule_names_is_shown(address: str) -> None:
    assert bulk.bulk_rule(address) is None


def test_the_channels_the_plan_calls_mail_are_the_two_mail_sources() -> None:
    assert mail.MAIL_CHANNELS == {imap.CHANNEL, o365.CHANNEL}
