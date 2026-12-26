# Authelia is the only way into this app. These cover both halves of that:
# every local username/password route is gone, and a real Authelia login --
# including a first-time one, which creates the account -- still works, with
# the server's own calls going to AUTHELIA_INTERNAL_URL. Also that Django admin
# rights follow Authelia's admin group, and nothing else.
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, override_settings

pytestmark = pytest.mark.django_db

LOGIN_URL = "/accounts/oidc/authelia/login/"
CALLBACK_URL = "/accounts/oidc/authelia/login/callback/"


@pytest.fixture
def fake_authelia():
    """A stand-in for the Authelia container. Like the real one, it builds
    the URLs in its discovery document from the Host/X-Forwarded-Proto it was
    asked with, which is the behavior InternalAutheliaTransport exists for.

    `sessions` maps a session cookie to that session's (username, groups).
    `session_check_status` forces the session check to answer with a failure."""
    fake = SimpleNamespace(seen=[], sessions={}, session_check_status=None)

    class Handler(BaseHTTPRequestHandler):
        def _reply_session_check(self):
            cookie = (self.headers.get("Cookie") or "").removeprefix("authelia_session=")
            headers = {}
            if fake.session_check_status:
                status = fake.session_check_status
            elif self.headers["X-Forwarded-Host"] != "auth.exploretheworld.tech":
                status = 403  # the real one's answer for a domain with no access rule
            elif cookie in fake.sessions:
                status = 200
                username, groups = fake.sessions[cookie]
                headers = {"Remote-User": username, "Remote-Groups": groups}
            else:
                status = 302
                headers = {"Location": "https://auth.exploretheworld.tech/"}
            self.send_response(status)
            for name, value in {**headers, "Content-Length": "0"}.items():
                self.send_header(name, value)
            self.end_headers()

        def _reply(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            fake.seen.append((self.path, self.headers["Host"]))
            if self.path == "/api/authz/forward-auth":
                return self._reply_session_check()
            base = f"{self.headers.get('X-Forwarded-Proto', 'http')}://{self.headers['Host']}"
            body = {
                "/.well-known/openid-configuration": {
                    "issuer": base,
                    "authorization_endpoint": f"{base}/api/oidc/authorization",
                    "token_endpoint": f"{base}/api/oidc/token",
                    "userinfo_endpoint": f"{base}/api/oidc/userinfo",
                },
                "/api/oidc/token": {"access_token": "t", "token_type": "bearer", "expires_in": 3600},
                "/api/oidc/userinfo": {
                    "sub": "authelia-user-1",
                    "preferred_username": "newperson",
                    "email": "newperson@example.com",
                    "email_verified": True,
                },
            }[self.path]
            payload = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = _reply

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with override_settings(AUTHELIA_INTERNAL_URL=f"http://127.0.0.1:{server.server_port}"):
        yield fake
    server.shutdown()


def log_in(client, session_cookie=None):
    """Goes through the whole Authelia login as `newperson`, and returns their
    account. `session_cookie` is the Authelia cookie the browser holds."""
    if session_cookie is not None:
        client.cookies["authelia_session"] = session_cookie
    state = parse_qs(urlsplit(client.get(LOGIN_URL)["Location"]).query)["state"][0]
    client.get(CALLBACK_URL, {"code": "abc", "state": state})
    user = get_user_model().objects.get(username="newperson")
    # Whatever happened with admin rights, the login itself went through.
    assert client.session["_auth_user_id"] == str(user.pk)
    return user


def admin_flags(user):
    return (user.is_staff, user.is_superuser)


@pytest.mark.parametrize("path", ["signup/", "password/reset/", "password/change/", "password/set/", "email/"])
def test_local_account_pages_do_not_exist(path):
    assert Client().get(f"/accounts/{path}").status_code == 404


def test_signup_post_creates_nobody():
    response = Client().post(
        "/accounts/signup/",
        {"username": "intruder", "password1": "correct-horse-9", "password2": "correct-horse-9"},
    )
    assert response.status_code == 404
    assert not get_user_model().objects.exists()


@pytest.mark.parametrize("url", ["/accounts/login/", "/admin/login/"])
def test_password_login_is_refused_even_with_the_right_password(url):
    # Staff, so the admin form would have let them in.
    get_user_model().objects.create_user(username="local", password="right-password", is_staff=True)
    client = Client()
    client.post(url, {"username": "local", "login": "local", "password": "right-password"})
    assert "_auth_user_id" not in client.session
    assert client.get("/api/videos/").status_code == 403


def test_admin_sends_logged_out_visitors_to_authelia():
    # Hop by hop rather than follow=True, which would run on into the login
    # view and its call to Authelia.
    client = Client()
    to_admin_login = client.get("/admin/")
    assert urlsplit(to_admin_login["Location"]).path == "/admin/login/"
    to_authelia = client.get(to_admin_login["Location"])
    assert urlsplit(to_authelia["Location"]).path == LOGIN_URL


def test_first_time_authelia_login_creates_account_and_grants_access(fake_authelia):
    client = Client()

    response = client.get(LOGIN_URL)
    assert response.status_code == 302
    target = urlsplit(response["Location"])
    # The browser must get the public URL, never the docker-internal one.
    assert f"{target.scheme}://{target.netloc}" == "https://auth.exploretheworld.tech"

    state = parse_qs(target.query)["state"][0]
    response = client.get(CALLBACK_URL, {"code": "abc", "state": state})
    assert response.status_code == 302

    user = get_user_model().objects.get()
    assert user.email == "newperson@example.com"
    assert user.socialaccount_set.get().uid == "authelia-user-1"
    assert client.get("/api/videos/").status_code == 200

    # Every server-side call arrived over the internal route, still addressed
    # to the public hostname.
    assert {path for path, _ in fake_authelia.seen} == {
        "/.well-known/openid-configuration", "/api/oidc/token", "/api/oidc/userinfo",
        "/api/authz/forward-auth",
    }
    assert {host for _, host in fake_authelia.seen} == {"auth.exploretheworld.tech"}


def test_admin_group_member_gets_a_working_admin_on_first_login(fake_authelia):
    fake_authelia.sessions["mine"] = ("newperson", "site_sceneclip,admins")
    client = Client()
    assert admin_flags(log_in(client, "mine")) == (True, True)
    # Not just let in: the models are actually there.
    assert client.get("/admin/videos/video/").status_code == 200


def test_admin_rights_follow_the_group_on_later_logins(fake_authelia):
    fake_authelia.sessions["mine"] = ("newperson", "site_sceneclip")
    assert admin_flags(log_in(Client(), "mine")) == (False, False)

    fake_authelia.sessions["mine"] = ("newperson", "admins,site_sceneclip")
    assert admin_flags(log_in(Client(), "mine")) == (True, True)

    fake_authelia.sessions["mine"] = ("newperson", "site_sceneclip")
    client = Client()
    assert admin_flags(log_in(client, "mine")) == (False, False)
    assert client.get("/admin/videos/video/").status_code != 200


def test_similarly_named_groups_do_not_grant_admin(fake_authelia):
    fake_authelia.sessions["mine"] = ("newperson", "lldap_admin,site_admins,admins2")
    assert admin_flags(log_in(Client(), "mine")) == (False, False)


@pytest.mark.parametrize("case", ["no cookie", "expired cookie", "someone else's cookie", "check fails"])
def test_without_a_clear_yes_an_existing_admin_loses_admin(fake_authelia, case):
    fake_authelia.sessions["mine"] = ("newperson", "admins")
    fake_authelia.sessions["boss"] = ("boss", "admins")
    assert admin_flags(log_in(Client(), "mine")) == (True, True)

    if case == "check fails":
        fake_authelia.session_check_status = 500
    cookie = {"no cookie": None, "expired cookie": "old", "someone else's cookie": "boss", "check fails": "mine"}[case]
    assert admin_flags(log_in(Client(), cookie)) == (False, False)


def test_login_survives_authelia_dropping_the_group_check(fake_authelia, monkeypatch):
    from requests import ConnectionError
    from videos.adapters import InternalAutheliaTransport

    real_send = InternalAutheliaTransport.send

    def flaky_send(self, request, **kwargs):
        if "forward-auth" in request.url:
            raise ConnectionError("gone")
        return real_send(self, request, **kwargs)

    monkeypatch.setattr(InternalAutheliaTransport, "send", flaky_send)
    fake_authelia.sessions["mine"] = ("newperson", "admins")
    assert admin_flags(log_in(Client(), "mine")) == (False, False)
