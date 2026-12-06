# Forward one chat call to the LiteLLM gateway.
# Port 4000 is only for this call. Register never goes here.


def gateway_url(saved_base, override):
    # Step 1. Inside Docker the gateway is litellm:4000. Otherwise use the address register returned.
    if isinstance(override, str) and override.strip() != "":
        return override.rstrip("/")
    return saved_base.rstrip("/")


def build_gateway_body(messages, stream, request_id):
    # Step 1. The pipe always asks for the chat alias. The caller does not choose the provider.
    spend = {"pipeId": "chat", "requestId": request_id}
    body = {
        "model": "chat-default",
        "messages": list(messages),
        "stream": bool(stream),
        "metadata": {
            "pipeId": "chat",
            "requestId": request_id,
            "spend_logs_metadata": spend,
        },
    }
    if stream:
        body["stream_options"] = {"include_usage": True}
    return body


def public_error(status_code, payload):
    # Step 1. Read the gateway message when it sent one.
    text = ""
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            text = str(error.get("message") or "")
        elif isinstance(error, str):
            text = error
    lowered = text.lower()

    # Step 2. Turn the cases a screen can explain into one sentence.
    if status_code == 429 or "rate limit" in lowered or "rate_limit" in lowered:
        return 429, "Rate limited, try again."
    if status_code == 402 or "budget" in lowered:
        return 402, "Budget is used up."
    if status_code >= 500:
        return 502, "The model is not answering. Try again."
    if text != "":
        return status_code, text
    return status_code, "The model could not answer."


def check_messages(body):
    # Step 1. The body must be a JSON object with a messages list.
    if not isinstance(body, dict):
        return "Request body must be a JSON object."
    messages = body.get("messages")
    if not isinstance(messages, list) or len(messages) == 0:
        return "messages must be a non-empty list."

    # Step 2. Each message needs a role and some content.
    index = 0
    while index < len(messages):
        message = messages[index]
        label = "messages[" + str(index) + "]"
        if not isinstance(message, dict):
            return label + " must be an object."
        role = message.get("role")
        if not isinstance(role, str) or role.strip() == "":
            return label + ".role must be a non-empty string."
        content = message.get("content")
        if isinstance(content, str) and content.strip() == "":
            return label + ".content must not be empty."
        if not isinstance(content, str) and not isinstance(content, list):
            return label + ".content must be text or a list."
        if isinstance(content, list) and len(content) == 0:
            return label + ".content must not be empty."
        index = index + 1
    return None


def forward_chat(http, gateway_base, key, messages, stream, request_id):
    # Step 1. Send the completion to the gateway with this pipe's virtual key.
    url = gateway_base.rstrip("/") + "/v1/chat/completions"
    headers = {
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
    }
    body = build_gateway_body(messages, stream, request_id)
    return http.post(url, json=body, headers=headers, timeout=180.0)


def open_chat_stream(http, gateway_base, key, messages, request_id):
    # Step 1. Open the same call as a stream. The caller reads the chunks.
    url = gateway_base.rstrip("/") + "/v1/chat/completions"
    headers = {
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
    }
    body = build_gateway_body(messages, True, request_id)
    return http.stream("POST", url, headers=headers, json=body, timeout=180.0)
