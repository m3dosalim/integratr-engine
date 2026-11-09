# Engine-side enable.
# This unblocks the virtual key, then tells the Pipe to resume work.
# The same key stays. The health address and config are not changed.

import httpx

from app.action_result import ok, reject
from app.litellm_client import LiteLLMError


def enable_pipe(pipe_id, store, http, litellm):
    # Step 1. Load the registration record.
    pipe = store.get_pipe(pipe_id)
    if pipe is None:
        return reject(404, "Pipe is not registered.")

    # Step 2. Only a disabled Pipe can be enabled.
    if pipe["desired_state"] != "disabled":
        return reject(409, "Pipe is not disabled.")

    # Step 3. Disable already required an address. Enable uses that same address.
    pipe_base_url = pipe["pipe_base_url"]
    if pipe_base_url is None or pipe_base_url == "":
        return reject(409, "Pipe has no address yet. It has not called ready.")

    # Step 4. Unblock the key first so the Pipe can call the Gateway when it resumes.
    try:
        litellm.unblock_key(pipe["virtual_key"])
    except LiteLLMError as error:
        return reject(502, "Virtual key was not unblocked: " + error.message)

    # Step 5. Tell the Pipe to resume. The Pipe's own route is POST /enable.
    enable_url = pipe_base_url + "/enable"
    try:
        response = http.post(enable_url, timeout=5.0)
    except httpx.HTTPError as error:
        _block_quietly(litellm, pipe["virtual_key"])
        return reject(502, "Pipe did not accept enable: " + str(error))

    # Step 6. A non-success answer means the Pipe is still disabled.
    if response.status_code < 200 or response.status_code >= 300:
        _block_quietly(litellm, pipe["virtual_key"])
        return reject(
            502,
            "Pipe did not accept enable. Status " + str(response.status_code) + ".",
        )

    # Step 7. Record active only after the key is open and the Pipe accepted.
    store.mark_enabled(pipe_id)
    return ok(
        {
            "id": pipe_id,
            "desiredState": "active",
            "keyBlocked": False,
        }
    )


def _block_quietly(litellm, virtual_key):
    try:
        litellm.block_key(virtual_key)
    except LiteLLMError:
        return
