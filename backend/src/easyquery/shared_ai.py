"""Use the signed-in ODN user's shared AI settings without retrieving stored credentials."""

import json
from typing import Literal

import httpx
from fastapi import HTTPException, Request

from easyquery.identity.odn import odn_config

Operation = Literal[
    "settings",
    "settings/save",
    "settings/delete",
    "settings/test",
    "github",
    "github/start",
    "github/poll",
    "chat",
]


def forward(request: Request, operation: Operation, data: dict[str, object]) -> object:
    ticket = getattr(request.state, "odn_ticket", None)
    verifier = getattr(request.state, "odn_verifier", None)
    if not isinstance(ticket, str) or not isinstance(verifier, str):
        raise HTTPException(status_code=409, detail="Shared AI requires an EasyQuery sign-in")
    origin, secret = odn_config()
    try:
        with (
            httpx.Client(
                timeout=160 if operation == "chat" else 100,
                follow_redirects=False,
                trust_env=False,
            ) as client,
            client.stream(
                "POST",
                f"{origin}/auth/ide/ai/{operation}",
                headers={"Authorization": f"Bearer {secret}"},
                json={"ticket": ticket, "verifier": verifier, **data},
            ) as response,
        ):
            if response.status_code == 204:
                return None
            if not response.is_success:
                errors = {
                    400: "Invalid provider settings or missing API key",
                    401: "Shared AI session expired or is invalid; sign in again",
                    403: "Shared AI access was denied",
                    404: "Shared AI operation is unavailable",
                    409: "AI request could not run; check provider settings and budget",
                    422: "Invalid shared AI request",
                    429: "Too many shared AI requests; try again later",
                }
                if response.status_code in errors:
                    raise HTTPException(
                        status_code=response.status_code, detail=errors[response.status_code]
                    )
                raise HTTPException(status_code=502, detail="Shared AI service is unavailable")
            content = bytearray()
            for chunk in response.iter_bytes():
                if len(content) + len(chunk) > 2 * 1024 * 1024:
                    raise HTTPException(status_code=502, detail="Shared AI response is too large")
                content.extend(chunk)
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="Shared AI service is unavailable") from None
    try:
        return json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(status_code=502, detail="Shared AI response is invalid") from None
