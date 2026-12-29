# Participant-leased Discussions directory

The existing generic /api/discussions endpoints are unchanged.
No new dependencies or credentials.
The SQLite database lives in the existing DATA_DIR volume.

## Protocol

GET /api/discussions/p2p requires the existing kvstore authentication.
GET /api/discussions/p2p/public returns only public rooms. Both return
protocol (clist-p2p-leases-v1), heartbeatSeconds (30), leaseSeconds (90), and
rooms. Each room contains roomId, name, application, public, joinInfo.peerId,
timestamp, expiresAt and participants (peerId and expiresAt). Times are Unix
seconds. Responses are not cacheable.

POST /api/discussions/p2p uses the existing Bearer token and a JSON object with
action, roomId (UUID v4), peerId (local transport identifier) and lease
(client-generated 32 random bytes encoded as 64 lowercase hex characters).
Additional fields:

- create: name, public (boolean).
- admit: targetPeerId; returns a one-use ticket (120 seconds), issued only by
  a current participant. The client calls this only after local admission.
- join: ticket; redeem on the admitted direct channel against the captured
  room and directory, using a new locally generated secret for the lease.
- heartbeat: renew the caller's own lease every 30 seconds while participating.
- leave: release the caller's lease; no whole-room deletion by name.

Each participant has an independent lease, and a room is listed only while at
least one lease exists. Explicit final departure removes it immediately.
A crashed client expires within 90 seconds of its last heartbeat. The directory
cannot guarantee a live network connection or prove PeerJS endpoint ownership:
clients must suppress a failed target and allow an explicit retry against another
current target, not automatically probe strangers. Directory admission does not
authorize content, PWS identity disclosure, or public CList identity disclosure.
Only transport identifiers are listed; account identifiers and lease/ticket
secrets are never exposed by listings. Public rooms advertise those transport
identifiers publicly. Client integration must communicate this before joining.

## Limits

100 rooms in all, 5 per account, 32 participants per room, 32 leases per
account, 8 pending admissions per participant. Rooms created through a
kvstore other than this server's own share 20 per kvstore host, so accounts
minted on one outside kvstore cannot fill the directory.

## Verification

test_p2p_rooms.py: pure SQLite protocol checks with temporary storage and an
injectable clock (no dependencies). test_p2p_http.py: the real Flask routes
with isolated data and fixed test identities; it needs the service's Python
packages, so run it in the built image (see CLAUDE.md). Live multi-client
testing remains necessary before enabling this protocol in CList.
