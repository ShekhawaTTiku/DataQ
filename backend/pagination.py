import base64
import json
from fastapi import HTTPException
from backend.storage import canonical_hash


def cursor_for(filters, *values):
    payload = json.dumps([canonical_hash("filters:1", filters),*values],ensure_ascii=False)
    return base64.urlsafe_b64encode(payload.encode()).decode()


def decode(cursor, filters, *types):
    try:
        if len(cursor)>4096:
            raise ValueError()
        fingerprint,*values = json.loads(base64.b64decode(cursor,altchars=b"-_",validate=True))
        if fingerprint!=canonical_hash("filters:1", filters) or tuple(map(type,values))!=types:
            raise ValueError()
        return values
    except (ValueError,TypeError,RecursionError) as exc:
        raise HTTPException(422,"Invalid cursor. Start again on the first page.") from exc
