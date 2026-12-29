"""HTTP-level checks for the participant-leased directory, through the real
Flask app and route registration. Isolated: a temporary DATA_DIR, and token
verification replaced by a fixed test mapping (no kvstore, no network).

Run inside the service image (it has Flask and the pinned shared packages):
    python -m unittest test_p2p_http -v
"""
import json
import os
import secrets
import tempfile
import unittest
import uuid

# The app reads its configuration at import time, so isolate it first.
_TMP = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = _TMP.name
os.environ["KVSTORE_URL"] = "https://kvstore.test"
os.environ["ADMIN_USERNAMES"] = "admin"

import app as service  # noqa: E402
import p2p_rooms  # noqa: E402
from clist_kvstore_auth.sync import Identity  # noqa: E402

HOME = "https://kvstore.test"
IDENTITIES = {
    "alice": Identity("alice", HOME, "did:web:kvstore.test:users:alice"),
    "bob": Identity("bob", HOME, "did:web:kvstore.test:users:bob"),
    "admin": Identity("admin", HOME, "did:web:kvstore.test:users:admin"),
    "visitor": Identity("visitor", "https://other.example", "did:web:other.example:users:visitor"),
}


def _fake_verify(auth):
    # Stands in for kvstore verification: "Bearer <name>" is that test identity.
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not token:
        return None, ({"error": "Authorization header required"}, 401)
    if token not in IDENTITIES:
        return None, ({"error": "Invalid token"}, 401)
    return IDENTITIES[token], None


service._verify_token = _fake_verify


class P2pHttp(unittest.TestCase):
    def setUp(self):
        self.client = service.app.test_client()
        self.leases = {}
        self._set_enabled("true")
        # Each test starts with an empty directory.
        with sqlite_conn() as db:
            db.execute("DELETE FROM p2p_rooms")

    def _set_enabled(self, value):
        r = self.client.put("/admin/settings", json={"ENABLED": value}, headers=auth("admin"))
        self.assertEqual(r.status_code, 200, r.get_json())

    def post(self, who, peer, **body):
        lease = self.leases.setdefault(peer, secrets.token_hex(32))
        return self.client.post("/api/discussions/p2p", headers=auth(who),
                                json={"peerId": peer, "lease": lease, **body})

    def create(self, who="alice", peer="peer-alice", name="Room", public=False, room=None):
        room = room or str(uuid.uuid4())
        return room, self.post(who, peer, action="create", roomId=room, name=name, public=public)

    def test_authentication_required_except_public_projection(self):
        self.assertEqual(self.client.get("/api/discussions/p2p").status_code, 401)
        self.assertEqual(self.client.post("/api/discussions/p2p", json={}).status_code, 401)
        self.assertEqual(self.client.get("/api/discussions/p2p", headers=auth("nobody")).status_code, 401)
        self.assertEqual(self.client.get("/api/discussions/p2p/public").status_code, 200)

    def test_listing_contract_and_no_secret_leakage(self):
        room, r = self.create(public=True)
        self.assertEqual(r.status_code, 201)
        admit = self.post("alice", "peer-alice", action="admit", roomId=room, targetPeerId="peer-bob")
        self.assertEqual(admit.status_code, 201)
        ticket = admit.get_json()["ticket"]
        joined = self.post("bob", "peer-bob", action="join", roomId=room, ticket=ticket)
        self.assertEqual(joined.status_code, 201)
        for path, headers in (("/api/discussions/p2p", auth("bob")), ("/api/discussions/p2p/public", {})):
            r = self.client.get(path, headers=headers)
            self.assertEqual(r.headers.get("Cache-Control"), "no-store")
            body = r.get_json()
            self.assertEqual((body["protocol"], body["heartbeatSeconds"], body["leaseSeconds"]),
                             ("clist-p2p-leases-v1", 30, 90))
            [listed] = body["rooms"]
            self.assertEqual(listed["roomId"], room)
            self.assertEqual(sorted(p["peerId"] for p in listed["participants"]), ["peer-alice", "peer-bob"])
            text = r.get_data(as_text=True)
            # Peer IDs are deliberately public; account identities and secrets are not.
            for secret in (*self.leases.values(), ticket, "users:alice", "users:bob", "did:web", "kvstore.test"):
                self.assertNotIn(secret, text)

    def test_private_room_absent_from_public_projection(self):
        self.create(public=False)
        self.assertEqual(self.client.get("/api/discussions/p2p/public").get_json()["rooms"], [])
        self.assertEqual(len(self.client.get("/api/discussions/p2p", headers=auth("bob")).get_json()["rooms"]), 1)

    def test_status_codes_for_unauthorized_operations(self):
        room, _ = self.create()
        # Absent participant heartbeat → 404; wrong lease → 403; guest can't admit → 404/403.
        self.assertEqual(self.post("bob", "peer-bob", action="heartbeat", roomId=room).status_code, 404)
        self.leases["peer-alice"] = secrets.token_hex(32)
        self.assertEqual(self.post("alice", "peer-alice", action="heartbeat", roomId=room).status_code, 403)
        self.assertEqual(self.post("bob", "peer-alice", action="leave", roomId=room).status_code, 403)
        bad_ticket = self.post("bob", "peer-bob", action="join", roomId=room, ticket=secrets.token_hex(32))
        self.assertEqual(bad_ticket.status_code, 403)

    def test_malformed_input(self):
        headers = {**auth("alice"), "Content-Type": "application/json"}
        self.assertEqual(self.client.post("/api/discussions/p2p", headers=auth("alice"),
                                          data="x").status_code, 415)
        self.assertEqual(self.client.post("/api/discussions/p2p", headers=headers, data="{").status_code, 400)
        self.assertEqual(self.client.post("/api/discussions/p2p", headers=headers, data="[]").status_code, 400)
        self.assertEqual(self.client.post("/api/discussions/p2p", headers=headers,
                                          data=json.dumps({"pad": "x" * 9000})).status_code, 413)
        room = str(uuid.uuid4())
        for body in ({"action": "explode", "roomId": room},
                     {"action": "create", "roomId": "not-a-uuid", "name": "R", "public": False},
                     {"action": "create", "roomId": room, "name": " padded ", "public": False},
                     {"action": "create", "roomId": room, "name": "R", "public": "yes"}):
            self.assertEqual(self.post("alice", "peer-alice", **body).status_code, 400, body)
        self.assertEqual(self.client.post("/api/discussions/p2p", headers=auth("alice"),
                                          json={"action": "heartbeat", "roomId": room, "peerId": "p",
                                                "lease": "short"}).status_code, 400)

    def test_admin_disable_gate_applies(self):
        self._set_enabled("false")
        self.assertEqual(self.client.get("/api/discussions/p2p", headers=auth("alice")).status_code, 503)
        self.assertEqual(self.client.get("/api/discussions/p2p/public").status_code, 503)
        self.assertEqual(self.create()[1].status_code, 503)
        self.assertEqual(self.client.get("/health").status_code, 200)

    def test_foreign_kvstore_allowance_through_http(self):
        saved = p2p_rooms.MAX_ISSUER_ROOMS
        p2p_rooms.MAX_ISSUER_ROOMS = 1
        try:
            self.assertEqual(self.create("visitor", "peer-v1", name="V1")[1].status_code, 201)
            self.assertEqual(self.create("visitor", "peer-v2", name="V2")[1].status_code, 429)
            # This server's own kvstore is not counted against that allowance.
            self.assertEqual(self.create("alice", "peer-a1", name="A1")[1].status_code, 201)
            self.assertEqual(self.create("bob", "peer-b1", name="B1")[1].status_code, 201)
        finally:
            p2p_rooms.MAX_ISSUER_ROOMS = saved

    def test_legacy_routes_unchanged(self):
        body = {"name": "Legacy", "application": "p2p-chat", "joinInfo": {"peerId": "x"}, "public": True}
        self.assertEqual(self.client.post("/api/discussions", headers=auth("alice"), json=body).status_code
                         in (200, 201), True)
        names = [d["name"] for d in self.client.get("/api/discussions", headers=auth("bob")).get_json()]
        self.assertIn("Legacy", names)
        public = [d["name"] for d in self.client.get("/api/discussions/public").get_json()]
        self.assertIn("Legacy", public)
        self.assertEqual(self.client.get("/api/discussions").status_code, 401)


def auth(who):
    return {"Authorization": f"Bearer {who}"}


def sqlite_conn():
    import sqlite3
    from contextlib import closing
    conn = sqlite3.connect(os.path.join(_TMP.name, "p2p_rooms.sqlite3"), isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")
    return closing(conn)


if __name__ == "__main__":
    unittest.main(verbosity=2)
