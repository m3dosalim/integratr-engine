# The only extra tool. Smolagents runs it. The Image pipe draws the picture.

import httpx
from smolagents import tool


def make_generate_image(image_pipe_url, on_artifact=None, http=None, ran=None):
    # Step 1. Close over the Image pipe address so the tool stays one function.
    base = str(image_pipe_url or "http://localhost:4400").rstrip("/")
    client = http if http is not None else httpx.Client(timeout=120.0)

    @tool
    def generate_image(prompt: str, aspect_ratio: str = "3:4", n: int = 1) -> str:
        """Draw one or more pictures. Use this only when the user asked for an image.

        Args:
            prompt: What the picture should show. Skip this tool for greetings and chat.
            aspect_ratio: One of 1:1, 3:4, 16:9, 9:16, 4:3. Use 3:4 unless they asked for another shape.
            n: How many images to generate (1-4). Default 1. Set higher when the user asks for multiple images.
        """
        count = max(1, min(int(n), 4))  # clamp 1-4
        response = client.post(
            base + "/v1/images/generations",
            json={"prompt": prompt, "aspect_ratio": aspect_ratio, "n": count},
        )
        if response.status_code != 200:
            if ran is not None:
                ran["generate_image"] = "failed"
            return "Image pipe did not return any pictures."

        payload = response.json()
        rows = payload.get("data") if isinstance(payload, dict) else None
        generated = 0
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    url = row.get("url")
                    if isinstance(url, str) and url != "":
                        if on_artifact is not None:
                            on_artifact(url, prompt)
                        generated += 1

        if generated == 0:
            if ran is not None:
                ran["generate_image"] = "failed"
            return "Image pipe did not return any pictures."
        if ran is not None:
            ran["generate_image"] = "ok"
        return f"{generated} image(s) generated successfully and displayed on canvas."

    return generate_image
