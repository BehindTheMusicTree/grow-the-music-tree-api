from rest_framework.request import Request
from rest_framework.throttling import SimpleRateThrottle


class SongsListThrottle(SimpleRateThrottle):
    """
    One budget shared by the song list and selection reads, per caller. Anonymous callers are keyed by the client
    address (proxy-aware through NUM_PROXIES, as in #811); authenticated callers by user; the pipeline key is a
    service identity with no user row. Admins are exempted by the viewset, not here.
    """

    scope = "songs-list"

    def get_cache_key(self, request: Request, view) -> str:
        if request.auth is None:
            return self.cache_format % {"scope": self.scope, "ident": f"anon:{self.get_ident(request)}"}
        if request.auth.role == "pipeline":
            return self.cache_format % {"scope": self.scope, "ident": "pipeline"}
        return self.cache_format % {"scope": self.scope, "ident": f"user:{request.user.pk}"}
