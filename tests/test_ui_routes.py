"""Stream D — every file the UI references must actually serve.

The help page, theme script, social image, and crawler files all
existed in ui/ with no route: the app header's Help link 404'd and
the theme toggle's script never loaded. These tests pin the routes
so the surfaces the pages link to cannot silently die again.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from research_analyst.server import create_app

client = TestClient(create_app(), raise_server_exceptions=False)


def test_help_page_serves():
    """Verify the help page serves as HTML naming the product."""
    r = client.get("/help.html")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "Research Analyst" in r.text


def test_privacy_page_serves_and_states_the_telemetry_truth():
    """Verify the privacy page states the telemetry truth as built: logs carry route, status,
    timing, and the key record id — never the key itself, IPs, or query strings — with 90-day
    retention and the contact address."""
    r = client.get("/privacy.html")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    # The page must describe the logging design as built: route/status/
    # timing + key record id, never raw keys, IPs, or query strings.
    assert "never the key itself" in r.text
    assert "90 days" in r.text
    assert "info@aimlds.org" in r.text


def test_theme_script_serves():
    """Verify the theme script serves as JavaScript."""
    r = client.get("/theme.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]


def test_og_image_serves():
    """Verify the Open Graph image serves as a real PNG."""
    r = client.get("/og-image.png")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_crawler_files_serve():
    """Verify robots.txt, sitemap.xml, and llms.txt all serve."""
    for path in ("/robots.txt", "/sitemap.xml", "/llms.txt"):
        r = client.get(path)
        assert r.status_code == 200, path


SELLER_STRIP = "Sold by 2351485 ALBERTA INC. (AIMLDS)"


def test_pricing_page_serves_with_the_transaction_standard():
    """Verify the pricing page meets the transaction standard: plain-terms buying section naming the
    seller of record, the seller strip, the adopted plan prices and allowances, and buy buttons
    posting the plan keys checkout accepts."""
    r = client.get("/pricing.html")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    # The standard's fixed items: the plain-terms buying section naming
    # the seller of record, and the seller strip in the footer.
    assert "Buying, in plain terms" in r.text
    assert "2351485 ALBERTA INC." in r.text
    assert "seller of record" in r.text
    assert SELLER_STRIP in r.text
    # The adopted plans and prices (the per-product variables).
    for text in ("$19", "$79", "$58", "$198", "100,000", "1,000,000"):
        assert text in r.text, text
    # Buy buttons post the plan keys the checkout endpoint accepts.
    for plan in ("app_pro", "app_team", "api_pro", "api_team"):
        assert f'data-plan="{plan}"' in r.text, plan


def test_terms_page_serves():
    """Verify the terms page serves with the paid-tiers/API/data-licensing section, including the
    never-sold-or-redistributed source-data term, and the seller strip."""
    r = client.get("/terms.html")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "9. Paid tiers, the API, and data licensing" in r.text
    assert "never sold, redistributed, or exported as raw source data" in r.text
    assert SELLER_STRIP in r.text


def test_seller_strip_on_every_page():
    # Transaction-page standard: the strip rides in the footer of every
    # page of the product — app, help, privacy, pricing, terms.
    """Verify the seller strip and the Stripe payments note ride in the footer of every product
    page."""
    for path in ("/", "/help.html", "/privacy.html", "/pricing.html", "/terms.html"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert SELLER_STRIP in r.text, path
        assert "Payments by Stripe" in r.text, path


def test_checkout_return_panel_is_wired_in_the_app():
    # The Stripe success URL lands on / with ?checkout=success and a
    # session id; the app must consume it and claim the key there.
    """Verify the app page carries the checkout-return panel that consumes the Stripe success
    redirect and claims the key via the billing claim endpoint."""
    r = client.get("/")
    assert r.status_code == 200
    assert 'id="checkout-result"' in r.text
    assert "/api/billing/claim" in r.text
    assert "/pricing.html" in r.text


def test_quant_screen_serves_as_its_own_page():
    """Verify Quant has its own screen (not a corner of the Analyst page): /quant.html and
    /quant serve the Quant page, which loads its own script and links back to the Analyst."""
    for path in ("/quant.html", "/quant"):
        r = client.get(path)
        assert r.status_code == 200
        assert "text/html" in r.headers["content-type"]
        assert 'id="quant-form"' in r.text
        assert 'src="/quant.js"' in r.text
        assert 'href="/"' in r.text


def test_quant_script_serves_and_targets_the_batch_contract():
    """Verify the Quant script serves as JavaScript, caps a study at 25 tickers, and calls the
    batch endpoint named in docs/QUANT-BATCH-CONTRACT.md."""
    r = client.get("/quant.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
    assert "QUANT_MAX_TICKERS = 25" in r.text
    assert "/api/research/quant/batch" in r.text


def test_analyst_page_links_to_quant():
    """Verify the Analyst front door carries the Analyst | Quant switch."""
    r = client.get("/")
    assert r.status_code == 200
    assert 'href="/quant.html"' in r.text
