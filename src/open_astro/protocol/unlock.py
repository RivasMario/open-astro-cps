"""RCMP ``UnlockSecurity`` (opcode ``0x0107``) seed->response transform.

Clean-room implementation of the 32-byte seed->response LFSR handshake used to
authenticate a Partition ``0x81`` write session, written from the wire protocol
specification in ``docs/re/RE_0107_UNLOCKSECURITY.md``.

Key finding: the response is derived purely from the radio's 32-byte seed and a
protocol initialization constant -- a self-synchronising LFSR scrambler with no
per-radio secret, no key input, and no asymmetric crypto.

Pure codec: this module computes bytes only. It does NOT talk to a radio; the
live exchange (send request -> read seed -> scramble -> send response) belongs to
the transport/write-session layer.
"""
from __future__ import annotations

# Protocol-specified initial 32-bit LFSR state for 0x0107 challenge-response.
_INIT_STATE = 0x51E88D21
# Feedback tap: bit 9 of the running state is XORed with each input bit.
_TAP_BIT = 9
# The scramble operates on a fixed 32-byte block.
SEED_LEN = 32
_MASK32 = 0xFFFFFFFF


def unlock_response(seed: bytes) -> bytes:
    """Return the 32-byte ``UnlockSecurity`` response for a 32-byte radio seed.

    Per the ``0x0107`` wire specification, for each output byte ``i`` (0..31):

    * the base value is ``seed[i]``;
    * the keystream is driven by the bits of ``seed[31 - i]`` (the input block is
      read in reverse), bits 7 down to 1 -- bit 0 is not processed, so the low
      bit of every byte passes through unchanged;
    * for each processed bit ``b``: ``fb = (in_bit_b) XOR (state >> 9 & 1)``, then
      the state advances ``state = (state * 2 + fb) & 0xFFFFFFFF``, and ``fb``
      is XORed into bit ``b`` of the output byte.
    """
    if len(seed) != SEED_LEN:
        raise ValueError(f"seed must be {SEED_LEN} bytes, got {len(seed)}")
    state = _INIT_STATE
    out = bytearray(SEED_LEN)
    for i in range(SEED_LEN):
        val = seed[i]
        in_byte = seed[SEED_LEN - 1 - i]
        for b in range(7, 0, -1):  # bits 7..1; bit 0 passes through unchanged
            fb = ((in_byte >> b) & 1) ^ ((state >> _TAP_BIT) & 1)
            state = (state * 2 + fb) & _MASK32
            val ^= fb << b
        out[i] = val & 0xFF
    return bytes(out)
