"""Minimal H.264 slice-header rewriter for the Bloggie converter.

The FS3 hardware decoder stalls on memory-management control operations (MMCO,
adaptive_ref_pic_marking_mode_flag=1), which its own encoder never emits. x264
emits them on the first P-frame after an open-GOP I-frame. With ref=1 every P-frame
references only the previous picture, so the MMCO is redundant; this module rewrites
such slice headers with the flag cleared and the operations removed. The CABAC slice
data is copied unchanged (it starts byte-aligned after cabac_alignment_one_bit).

Supports what x264 emits for this camera: Main profile, progressive, CABAC,
pic_order_cnt_type 0 or 2, single slice group, no weighted prediction.
"""


def unescape(nal: bytes) -> bytes:
    out, z = bytearray(), 0
    for b in nal:
        if z >= 2 and b == 3:
            z = 0
            continue
        out.append(b)
        z = z + 1 if b == 0 else 0
    return bytes(out)


def escape(rbsp: bytes) -> bytes:
    out, z = bytearray(), 0
    for b in rbsp:
        if z >= 2 and b <= 3:
            out.append(3)
            z = 0
        out.append(b)
        z = z + 1 if b == 0 else 0
    return bytes(out)


class BR:
    def __init__(self, data):
        self.d, self.p = data, 0

    def u(self, n):
        v = 0
        for _ in range(n):
            v = (v << 1) | ((self.d[self.p >> 3] >> (7 - (self.p & 7))) & 1)
            self.p += 1
        return v

    def ue(self):
        z = 0
        while self.u(1) == 0:
            z += 1
        return (1 << z) - 1 + self.u(z)

    def se(self):
        k = self.ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)


class BW:
    def __init__(self):
        self.bits = []

    def u(self, n, v):
        for i in range(n - 1, -1, -1):
            self.bits.append((v >> i) & 1)

    def ue(self, v):
        v += 1
        n = v.bit_length()
        self.u(n - 1, 0)
        self.u(n, v)

    def se(self, v):
        self.ue(2 * v - 1 if v > 0 else -2 * v)

    def copy(self, br, start, end):
        for p in range(start, end):
            self.bits.append((br.d[p >> 3] >> (7 - (p & 7))) & 1)

    def tobytes(self):
        b = self.bits + [0] * (-len(self.bits) % 8)
        return bytes(int("".join(map(str, b[i:i+8])), 2) for i in range(0, len(b), 8))


def parse_sps(sps: bytes):
    r = BR(unescape(sps)[1:])
    profile = r.u(8); r.u(8); r.u(8); r.ue()
    if profile in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
        raise ValueError("high profiles not supported")
    p = {"log2_frame_num": r.ue() + 4, "poc_type": r.ue()}
    if p["poc_type"] == 0:
        p["log2_poc_lsb"] = r.ue() + 4
    elif p["poc_type"] == 1:
        raise ValueError("poc type 1 not supported")
    p["max_num_ref_frames"] = r.ue(); r.u(1)
    p["mb_w"] = r.ue() + 1; p["mb_h"] = r.ue() + 1
    p["frame_mbs_only"] = r.u(1)
    p["profile"] = profile
    return p


def slice_compatible(a, b):
    """True if slices coded against SPS a parse identically against SPS b."""
    keys = ("log2_frame_num", "poc_type", "log2_poc_lsb", "frame_mbs_only", "mb_w", "mb_h", "profile")
    return all(a.get(k) == b.get(k) for k in keys)


def parse_pps(pps: bytes):
    r = BR(unescape(pps)[1:])
    r.ue(); r.ue()
    p = {"cabac": r.u(1), "bottom_field_poc": r.u(1)}
    if r.ue() != 0:
        raise ValueError("slice groups not supported")
    r.ue(); r.ue()
    p["weighted_pred"] = r.u(1); p["weighted_bipred"] = r.u(2)
    r.se(); r.se(); r.se()
    p["deblock_ctrl"] = r.u(1); r.u(1); p["redundant"] = r.u(1)
    return p


def _bits(v, n):
    return [(v >> i) & 1 for i in range(n - 1, -1, -1)]


def rewrite_slice(nal: bytes, sps, pps, retarget=None) -> bytes:
    """Rewrite a slice header (IDR or non-IDR; I, P or B) the way the FS3 encoder
    writes it, keeping the slice data unchanged:
      - MMCO removed (adaptive_ref_pic_marking_mode_flag = 0)
      - deblocking fields removed (the PPS flag is cleared by rewrite_pps); only when
        they hold the defaults (idc 0, offsets 0), so decoding is unaffected
      - idr_pic_id -> 0
      - retarget={"frame_num": n, "fn_bits": b, "poc_lsb": p, "poc_bits": q}:
        rewrite frame_num to b bits and write/insert pic_order_cnt_lsb (q bits), so
        the slice parses against the camera's SPS (poc type 0).
    Returns the NAL unchanged if nothing needs changing."""
    t = nal[0] & 0x1F
    ref_idc = (nal[0] >> 5) & 3
    if t not in (1, 5):
        return nal
    rbsp = unescape(nal)
    r = BR(rbsp[1:])
    r.ue()
    st = r.ue() % 5               # 0 P, 1 B, 2 I
    r.ue()
    fn_start = r.p; r.u(sps["log2_frame_num"]); fn_end = r.p
    if not sps["frame_mbs_only"] and r.u(1):
        r.u(1)
    edits = []                    # (start, end, bits to write instead)
    if t == 5:
        s0 = r.p
        if r.ue() != 0:           # idr_pic_id (the FS3 always writes 0)
            edits.append((s0, r.p, [1]))
    poc_at = r.p
    poc_span = None
    if sps["poc_type"] == 0:
        r.u(sps["log2_poc_lsb"]); poc_span = (poc_at, r.p)
        if pps["bottom_field_poc"]:
            r.se()
    if retarget:
        edits.append((fn_start, fn_end, _bits(retarget["frame_num"], retarget["fn_bits"])))
        pbits = _bits(retarget["poc_lsb"], retarget["poc_bits"])
        if poc_span:
            edits.append((poc_span[0], poc_span[1], pbits))
        else:
            edits.append((poc_at, poc_at, pbits))   # insert (source had poc type 2)
    if pps["redundant"]:
        r.ue()
    if st == 1:
        r.u(1)                    # direct_spatial_mv_pred_flag
    if st in (0, 1):
        if r.u(1):                # num_ref_idx_active_override_flag
            r.ue()
            if st == 1:
                r.ue()
        for _ in range(2 if st == 1 else 1):
            if r.u(1):            # ref_pic_list_modification_flag
                while True:
                    if r.ue() == 3:
                        break
                    r.ue()
    if (pps["weighted_pred"] and st == 0) or (pps["weighted_bipred"] == 1 and st == 1):
        raise ValueError("weighted prediction not supported")
    if ref_idc:
        if t == 5:
            r.u(1); r.u(1)        # no_output_of_prior_pics, long_term_reference
        else:
            mm = r.p
            if r.u(1):
                while True:
                    op = r.ue()
                    if op == 0:
                        break
                    if op in (1, 3): r.ue()
                    if op == 2: r.ue()
                    if op in (3, 6): r.ue()
                    if op == 4: r.ue()
                edits.append((mm, r.p, [0]))        # flag 0, no ops
    if pps["cabac"] and st != 2:
        r.ue()                    # cabac_init_idc
    r.se()                        # slice_qp_delta
    db_start = r.p
    if pps["deblock_ctrl"]:
        idc = r.ue(); a = b = 0
        if idc != 1:
            a = r.se(); b = r.se()
        if (idc, a, b) != (0, 0, 0):
            raise ValueError("non-default deblocking in slice; cannot drop fields")
    db_end = r.p
    if db_end != db_start:
        edits.append((db_start, db_end, []))        # drop deblock fields
    hdr = bytes([norm_ref_idc(nal[0])])
    if not edits:
        return hdr + nal[1:]

    w = BW(); pos = 0
    for s, e, bits in sorted(edits, key=lambda x: (x[0], x[1])):
        w.copy(r, pos, s); w.bits += bits; pos = e
    if not pps["cabac"]:
        # CAVLC: data follows the header unaligned; shift the rest bit-exactly
        body = rbsp[1:]
        stop = len(body) * 8 - 1
        while stop >= 0 and not (body[stop >> 3] >> (7 - (stop & 7))) & 1:
            stop -= 1
        w.copy(r, pos, stop)
        w.bits.append(1)          # rbsp_stop_one_bit
        return hdr + escape(w.tobytes())
    w.copy(r, pos, db_end)
    while r.p & 7:
        r.u(1)                    # cabac_alignment_one_bit (skip the old ones)
    data = rbsp[1 + (r.p >> 3):]
    while len(w.bits) % 8:
        w.bits.append(1)          # cabac_alignment_one_bit
    return hdr + escape(w.tobytes() + data)


def norm_ref_idc(b0: int) -> int:
    """nal_ref_idc -> 1 when non-zero (the FS3 writes 1; any non-zero value has the
    same decoding meaning)."""
    return (b0 & 0x9F) | 0x20 if b0 & 0x60 else b0


def rewrite_pps(pps_nal: bytes) -> bytes:
    """Same PPS with deblocking_filter_control_present_flag = 0."""
    rbsp = unescape(pps_nal)
    r = BR(rbsp[1:])
    r.ue(); r.ue(); r.u(1); r.u(1)
    r.ue(); r.ue(); r.ue(); r.u(1); r.u(2)
    r.se(); r.se(); r.se()
    pos = r.p
    if r.u(1) == 0:
        return bytes([norm_ref_idc(pps_nal[0])]) + pps_nal[1:]
    r.u(1); r.u(1)                # constrained_intra_pred, redundant_pic_cnt_present
    end = r.p
    # what follows must be just rbsp_trailing_bits (1 then zeros), i.e. no
    # High-profile PPS extension (transform_8x8_mode etc.)
    total = (len(rbsp) - 1) * 8
    tail = [(rbsp[1 + (p >> 3)] >> (7 - (p & 7))) & 1 for p in range(end, total)]
    if not tail or tail[0] != 1 or any(tail[1:]):
        raise ValueError("PPS has extensions; not supported")
    w = BW()
    w.copy(r, 0, pos)
    w.u(1, 0)
    w.copy(r, pos + 1, end)
    w.u(1, 1)                     # rbsp_stop_one_bit
    return bytes([norm_ref_idc(pps_nal[0])]) + escape(w.tobytes())
