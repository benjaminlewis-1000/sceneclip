"""Custom allauth adapter, for three things stock allauth doesn't do:

- Log the real reason behind a social-login failure. Stock allauth calls
  on_authentication_error() with the exception/error before rendering its
  generic "Third-Party Login Failure" page, but never logs it anywhere, so a
  misconfigured OIDC client is otherwise a silent, undebuggable dead end.
- Reach Authelia over the docker network instead of its public URL.
- Make members of Authelia's admin group Django admins.
"""
import logging
from urllib.parse import urlsplit

from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.conf import settings
from requests import RequestException
from requests.adapters import HTTPAdapter

logger = logging.getLogger("allauth")


class InternalAutheliaTransport(HTTPAdapter):
    """Sends requests addressed to Authelia's public URL to its container.

    Simply pointing allauth's server_url at http://authelia:9091 doesn't
    work: Authelia builds every URL in its discovery document from the host
    it was asked on, so the browser would then be redirected to
    http://authelia:9091/..., which only exists inside docker. Keeping the
    public URL everywhere and only changing where the connection goes -- with
    the original host and scheme passed along in the headers, exactly as a
    reverse proxy would -- makes Authelia answer as its public self.
    """

    def __init__(self, internal_url, **kwargs):
        self.internal_url = internal_url.rstrip("/")
        super().__init__(**kwargs)

    def send(self, request, **kwargs):
        public = urlsplit(request.url)
        # A copy, so the caller's request still shows the public URL.
        request = request.copy()
        request.headers["Host"] = public.netloc
        request.headers["X-Forwarded-Proto"] = public.scheme
        request.url = self.internal_url + public.path + (f"?{public.query}" if public.query else "")
        return super().send(request, **kwargs)


class SceneClipSocialAccountAdapter(DefaultSocialAccountAdapter):
    def get_requests_session(self):
        # allauth makes all of its server-side provider calls (discovery,
        # token exchange, user info) through this session. Mounted on
        # Authelia's URL only; anything else connects normally.
        session = super().get_requests_session()
        if settings.AUTHELIA_INTERNAL_URL:
            session.mount(
                f"{settings.AUTHELIA_PUBLIC_URL}/",
                InternalAutheliaTransport(settings.AUTHELIA_INTERNAL_URL),
            )
        return session

    def pre_social_login(self, request, sociallogin):
        """Match the user's admin rights to Authelia's admin group.

        Runs on every login, after allauth has looked up the account and
        before it logs them in. A first-time user isn't saved yet at this
        point; allauth does that next, and the flags set here go with it.
        """
        super().pre_social_login(request, sociallogin)
        user = sociallogin.user
        is_admin = self._is_authelia_admin(request, sociallogin)
        if (user.is_staff, user.is_superuser) == (is_admin, is_admin):
            return
        # Both flags: is_staff only opens /admin/, and without is_superuser
        # (or per-model permissions, which nothing here assigns) it's empty.
        user.is_staff = user.is_superuser = is_admin
        if user.pk:
            user.save(update_fields=["is_staff", "is_superuser"])
        logger.info("Admin rights %s for %s", "granted" if is_admin else "removed", user)

    def _is_authelia_admin(self, request, sociallogin):
        """Ask Authelia, the way a reverse proxy would, who this browser's
        Authelia session belongs to and which groups they're in.

        The OIDC login itself carries no groups: that would need the "groups"
        scope added to this client in Authelia's own config. Authelia's
        session cookie covers all of *.exploretheworld.tech, so it's already
        on this request.

        Anything short of a clear yes means no admin rights, though login
        still succeeds. Keeping the old rights instead would let someone
        removed from the group stay admin by withholding the cookie.
        """
        username = sociallogin.account.extra_data.get("preferred_username")
        try:
            response = self.get_requests_session().get(
                f"{settings.AUTHELIA_PUBLIC_URL}/api/authz/forward-auth",
                # Only Authelia's cookie; it has no use for our session's.
                cookies={"authelia_session": request.COOKIES.get("authelia_session", "")},
                headers={
                    # The page we claim to be guarding. It has to be one that
                    # Authelia's access_control rules allow for any signed-in
                    # user, which its own portal is. sceneclip's domain has no
                    # rule there, so asking about that is a 403 for everyone.
                    "X-Forwarded-Method": "GET",
                    "X-Forwarded-Proto": "https",
                    "X-Forwarded-Host": urlsplit(settings.AUTHELIA_PUBLIC_URL).netloc,
                    "X-Forwarded-Uri": "/",
                },
                # "Not signed in" is a redirect to the login page, which would
                # otherwise be followed and end in a misleading 200.
                allow_redirects=False,
                timeout=5,
            )
        except RequestException as exc:
            logger.warning("No admin rights for %s: couldn't ask Authelia for groups: %r", username, exc)
            return False

        session_user = response.headers.get("Remote-User")
        # The cookie and the OIDC login normally belong to the same person, but
        # they're separate credentials, so don't assume it.
        if response.status_code != 200 or not username or session_user != username:
            logger.warning(
                "No admin rights for %s: Authelia's session check returned %s for user %s",
                username, response.status_code, session_user,
            )
            return False
        groups = [group.strip() for group in response.headers.get("Remote-Groups", "").split(",")]
        return settings.AUTHELIA_ADMIN_GROUP in groups

    def on_authentication_error(self, request, provider, error=None, exception=None, extra_context=None):
        logger.error(
            "Social login failed for provider=%s error=%s exception=%r extra_context=%s",
            provider, error, exception, extra_context,
        )
        super().on_authentication_error(
            request, provider, error=error, exception=exception, extra_context=extra_context
        )
