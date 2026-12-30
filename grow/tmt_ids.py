"""Stable TMT identifiers, shared by the kinds of objects that carry one."""

import hashlib

# Crockford base32, lowercased: 50 bits in 10 characters.
_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
_BITS = 50


def mint(prefix: str, namespace: str, identity: str, attempt: int = 0) -> str:
    seed = f"{namespace}{identity}" if attempt == 0 else f"{namespace}{identity}#{attempt}"
    value = int.from_bytes(hashlib.sha256(seed.encode()).digest(), "big") >> (256 - _BITS)
    return prefix + "".join(_ALPHABET[(value >> shift) & 31] for shift in range(_BITS - 5, -1, -5))


def fresh(prefix: str, namespace: str, identity: str, taken: set[str]) -> str:
    """The first ID of `identity` that nothing holds, added to `taken`."""
    attempt = 0
    while (candidate := mint(prefix, namespace, identity, attempt)) in taken:
        attempt += 1
    taken.add(candidate)
    return candidate
