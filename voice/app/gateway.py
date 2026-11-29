# Addresses this Voice pipe sends to the gateway.


def gateway_url(saved_base, override):
    if isinstance(override, str) and override.strip() != "":
        return override.rstrip("/")
    return saved_base.rstrip("/")
