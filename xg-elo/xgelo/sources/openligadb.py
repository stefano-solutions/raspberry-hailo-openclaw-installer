"""OpenLigaDB (api.openligadb.de): final 2. Bundesliga table, used only to know in
which order promoted clubs finished (which relegated club's Elo they inherit)."""

import json

from .http import Client


def fetch_second_division_table(season: int, client: Client | None = None) -> list[str]:
    client = client or Client()
    body = client.get(f"https://api.openligadb.de/getbltable/bl2/{season}")
    data = json.loads(body.decode("utf-8"))
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"OpenLigaDB: no 2. Bundesliga table for {season}")
    return [entry.get("teamName") or entry.get("shortName") or "" for entry in data]
