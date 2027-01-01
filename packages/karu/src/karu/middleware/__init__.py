"""HTTP middleware protocol, stacks, and built-in security/CORS/input middleware."""

from karu.feature.middleware import RequireFeature
from karu.middleware.base import (
    Middleware,
    MiddlewareFn,
    MiddlewareStack,
    MiddlewareStacks,
    Next,
    compose,
    middleware_func,
)
from karu.middleware.cache_headers import CacheHeaders
from karu.middleware.cors import HandleCORS
from karu.middleware.input import DEFAULT_TRIM_EXCEPT, ConvertEmptyStrings, TrimStrings
from karu.middleware.security import SecurityHeaders, TrustHosts
from karu.middleware.signature import ValidateSignature
from karu.middleware.site_lock import DEFAULT_SITE_LOCK_EXEMPT, SiteLock
from karu.middleware.spoofing import ALLOWED_SPOOF_METHODS, PEEK_LIMIT, SpoofMethods
from karu.middleware.stale_reads import PreventStaleDatabaseReads

__all__ = [
    "ALLOWED_SPOOF_METHODS",
    "DEFAULT_SITE_LOCK_EXEMPT",
    "DEFAULT_TRIM_EXCEPT",
    "PEEK_LIMIT",
    "CacheHeaders",
    "ConvertEmptyStrings",
    "HandleCORS",
    "Middleware",
    "MiddlewareFn",
    "MiddlewareStack",
    "MiddlewareStacks",
    "Next",
    "PreventStaleDatabaseReads",
    "RequireFeature",
    "SecurityHeaders",
    "SiteLock",
    "SpoofMethods",
    "TrimStrings",
    "TrustHosts",
    "ValidateSignature",
    "compose",
    "middleware_func",
]
