# Agent model calls go only to the LiteLLM gateway.


def gateway_url(saved_base, override):
    # Step 1. Inside Docker the gateway is litellm:4000. Otherwise use the address register returned.
    if isinstance(override, str) and override.strip() != "":
        return override.rstrip("/")
    return saved_base.rstrip("/")
