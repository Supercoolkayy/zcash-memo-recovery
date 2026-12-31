"""Public regtest data. This synthetic payload has no application keys or chat content."""


def payload(slot):
    if slot == 128:
        # ZIP 302 arbitrary bytes. Embedded zeros and a nonzero last byte catch truncation.
        return b"\xff" + bytes((37 * i + 11) % 256 for i in range(511))
    return f"invite-{slot:03}".encode()


def value(slot):
    return 0 if slot == 128 else 1_000_000 + slot
