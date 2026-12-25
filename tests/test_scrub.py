import time

import pytest

from bugloop.scrub import clean_url, scrub_source, scrub_text

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abc-DEF_123"
UUID = "3f2b8c1e-9a4d-4c55-8f0e-1b2c3d4e5f60"


@pytest.mark.parametrize(
    "text",
    [
        "password=S3cr3t!",
        "password: S3cr3t!",
        "my password is S3cr3t!",
        '{"password": "S3cr3t!"}',
        "{'api_key': 'S3cr3t!'}",
        '{\\"access_token\\": \\"S3cr3t!\\"}',
        "DB_PASSWORD=S3cr3t!",
        "client_secret => S3cr3t!",
        'password="two words S3cr3t!"',
        "Cookie: a=1; sessionid=S3cr3t!",
        "Authorization: Digest S3cr3t!",
        "Bearer S3cr3t.S3cr3t",
        "postgres://admin:S3cr3t!@db/app",
        "GET https://example.com/a?x=S3cr3t!&y=1#S3cr3t!",
        "GET /a/b?code=S3cr3t! 500",
    ],
)
def test_secrets_are_removed(text):
    assert "S3cr3t" not in scrub_text(text)


def test_tokens_and_identifiers():
    assert JWT not in scrub_text(f"sent {JWT} there")
    assert UUID not in scrub_text(f"POST /appointments/{UUID}/payment-proof/ failed")


@pytest.mark.parametrize(
    "text",
    [
        "The save button does nothing. Is it broken?",
        "I click a/b and nothing happens",
        "The token expired, so I signed in again",
        "Basic plan customers cannot pay",
        "Total is 12:30, not 12.30",
        "I forgot my password and the reset page is blank",
    ],
)
def test_ordinary_words_survive(text):
    assert scrub_text(text) == text


def test_control_characters_and_length():
    assert scrub_text("a\x00b") == "ab"  # PostgreSQL refuses NUL
    assert len(scrub_text("x" * 50_000, 100)) == 100


def test_a_secret_across_the_limit_is_removed():
    assert "S3cr" not in scrub_text("x" * 90 + " password=S3cr3t", 104)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://e.com/book/?date=2026-01-01&x=1#top", "https://e.com/book/?date=&x="),
        ("https://u:p@e.com/", "https://e.com/"),
        (f"https://e.com/a/{UUID}/b", "https://e.com/a/[id]/b"),
        ("/reset/MQ/c3ab8ff13720e8ad9047dd39466b3c89/", "/reset/MQ/[id]/"),
        ("/blog/how-to-report-a-problem-well/", "/blog/how-to-report-a-problem-well/"),
        ("/orders/1234/", "/orders/1234/"),
        ("javascript:alert(1)", ""),
        ("https://[broken", ""),
        (None, ""),
    ],
)
def test_clean_url(url, expected):
    assert clean_url(url) == expected


def test_source_stays_readable():
    for line in ("token = get_token(request)", "login(password=password)", 'f"/x?key={key}"'):
        assert scrub_source(line) == line
    assert "S3cr3t" not in scrub_source('PASSWORD = "S3cr3t"')
    assert "S3cr3t" not in scrub_source("config['api_key'] = 'S3cr3t'")


def test_custom_scrubber_runs_as_well(bugloop):
    bugloop(SCRUBBER=lambda text: text.replace("Maria", "[name]"))
    assert scrub_text("Maria password=x1") == "[name] password=[removed]"


@pytest.mark.parametrize("piece", ["token", "a", "/", "a.", "eyJ-", "http://", "password "])
def test_hostile_text_is_cleaned_quickly(piece):
    start = time.perf_counter()
    scrub_text((piece * 7000)[:7000])
    scrub_source(piece * 200)
    assert time.perf_counter() - start < 2


def test_half_an_emoji_is_removed():
    assert scrub_text("sad \ud83d face \U0001f600") == "sad  face \U0001f600"
