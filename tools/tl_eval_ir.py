#!/usr/bin/env python3
"""Trade Lab evaluator IR (Stage 2 step 1).

ONE definition of the candidate evaluator (the script port of tl_reference_model.evaluate), written as a small
list-of-statements IR that is BOTH

  1. emitted as Paradox script (tools/generate.py -> common/scripted_effects/tl_effects.txt), and
  2. executed by a CFixedPoint simulator (class Sim) that rounds every intermediate to 1e-5,
     used by tools/tl_eval_sim.py to check the port against the oracle before the in-game click.

IR statements (all variable names are bare; the emitter prefixes them with tl_ae_ and writes them as player-scope
variables, `var:tl_ae_x`):
  ("set", d, x)            d = x             (x: variable name (str) or number literal)
  ("op", sym, d, b)        d = d sym b       (sym in + - * /; b: variable or literal; ONE rounding per op)
  ("if", cond, then, else)
  ("call", proc)
  cond: ("cmp", a, op, b) with op in < <= > >= = != | ("and", c..) | ("or", c..) | ("not", c)
Expressions are written as nested tuples (op, a, b) and compiled left-to-right into ("set"/"op") sequences so that
the fixed-point ORDER of operations is exactly the written order (design 3.5: divide large by large first, multiply by
the volume step last).  No min/max/abs/sqrt/loops exist in the script language we use: everything is if/else and
unrolled calls.
"""
from __future__ import annotations

import re

PFX = "tl_ae_"
FXS = 100000
INT64 = 2 ** 63

# ---------------------------------------------------------------------------
# DSL
# ---------------------------------------------------------------------------
def isvar(x):
    return isinstance(x, str)


def vars_of(e):
    if isvar(e):
        return {e}
    if isinstance(e, tuple):
        return vars_of(e[1]) | vars_of(e[2])
    return set()


def _comp(e, dst, out, depth):
    if isinstance(e, tuple):
        sym, a, b = e
        assert sym in "+-*/", sym
        assert dst not in vars_of(b), "dst %s read in right operand %r" % (dst, b)
        _comp(a, dst, out, depth)
        if isinstance(b, tuple):
            t = "t%d" % depth
            _comp(b, t, out, depth + 1)
            rb = t
        else:
            rb = b
        out.append(("op", sym, dst, rb))
    else:
        if e != dst:
            out.append(("set", dst, e))


def S(dst, e):
    """dst = expression (compiled left to right)."""
    out = []
    _comp(e, dst, out, 0)
    return out


def IF(c, then, els=None):
    return [("if", c, list(then), list(els or []))]


def CALL(name):
    return [("call", name)]


def FLOOR(dst, src):
    """dst = floor(src) (Stage B part 2; script: set_variable value = { value = var:src floor = yes }, same grammar as
    GAME common/script_values/politics_values.txt:41 and the mod's own tl_int_dir decode)."""
    return [("floor", dst, src)]


def cmp_(a, op, b):
    return ("cmp", a, op, b)


def LT(a, b): return cmp_(a, "<", b)
def LE(a, b): return cmp_(a, "<=", b)
def GT(a, b): return cmp_(a, ">", b)
def GE(a, b): return cmp_(a, ">=", b)
def EQ(a, b): return cmp_(a, "=", b)
def NE(a, b): return cmp_(a, "!=", b)
def AND(*c): return ("and",) + c
def OR(*c): return ("or",) + c
def NOT(c): return ("not", c)


PROCS = {}


def proc(name, inputs=()):
    def deco(fn):
        PROCS[name] = dict(body=fn(), inputs=tuple(inputs))
        return fn
    return deco


# ---------------------------------------------------------------------------
# fixed-point helpers (CFixedPoint: 5 decimals, int64 raw)
# ---------------------------------------------------------------------------
def raw(x):
    """literal -> raw int (a literal is parsed to 1e-5)."""
    return int(round(x * FXS))


def fmt_lit(x):
    s = ("%.5f" % x).rstrip("0").rstrip(".")
    if s in ("-0", ""):
        s = "0"
    assert abs(float(s) - x) < 1e-9, ("literal not representable in 5 decimals", x)
    return s


class SimError(Exception):
    pass


class Sim:
    """CFixedPoint simulator.  mode 'trunc' (toward zero, C integer division) or 'round' (half away from zero)."""

    def __init__(self, mode="trunc", procs=None):
        assert mode in ("trunc", "round")
        self.mode = mode
        self.procs = procs or PROCS
        self.v = {}
        self.maxraw = 0
        self.maxprod = 0          # largest |raw_a * raw_b| of any multiplication (int64 intermediate check)
        self.maxdivnum = 0        # largest |raw_a * 1e5| of any division
        self.nops = 0
        self.depth = 0

    # -- raw arithmetic ------------------------------------------------------
    def _scale(self, num, den):
        """num/den with the configured rounding, den > 0 after sign normalisation."""
        if den < 0:
            num, den = -num, -den
        q, r = divmod(abs(num), den)
        if self.mode == "round" and 2 * r >= den:
            q += 1
        return q if num >= 0 else -q

    def mul(self, a, b):
        p = a * b
        self.maxprod = max(self.maxprod, abs(p))
        return self._scale(p, FXS)

    def div(self, a, b):
        if b == 0:
            raise SimError("division by zero")
        n = a * FXS
        self.maxdivnum = max(self.maxdivnum, abs(n))
        return self._scale(n, b)

    # -- state -----------------------------------------------------------------
    def setv(self, name, x):
        """host-side set: x float (parsed like a literal)."""
        self.v[name] = raw(x)

    def getf(self, name):
        return self.v[name] / FXS

    def _val(self, x):
        if isvar(x):
            if x not in self.v:
                raise SimError("read of unset variable %s" % x)
            return self.v[x]
        return raw(x)

    def _cmp(self, c):
        _, a, op, b = c
        x, y = self._val(a), self._val(b)
        return {"<": x < y, "<=": x <= y, ">": x > y, ">=": x >= y, "=": x == y, "!=": x != y}[op]

    def cond(self, c):
        k = c[0]
        if k == "cmp":
            return self._cmp(c)
        if k == "and":
            return all(self.cond(x) for x in c[1:])
        if k == "or":
            return any(self.cond(x) for x in c[1:])
        if k == "not":
            return not self.cond(c[1])
        raise ValueError(k)

    def run(self, body):
        for st in body:
            k = st[0]
            if k == "set":
                self.v[st[1]] = self._val(st[2])
            elif k == "op":
                _, sym, d, b = st
                x = self._val(d)
                y = self._val(b)
                if sym == "+":
                    r = x + y
                elif sym == "-":
                    r = x - y
                elif sym == "*":
                    r = self.mul(x, y)
                else:
                    r = self.div(x, y)
                self.nops += 1
                self.v[d] = r
            elif k == "floor":
                x = self._val(st[2])
                self.v[st[1]] = (x // FXS) * FXS
                self.nops += 1
            elif k == "if":
                self.run(st[2] if self.cond(st[1]) else st[3])
            elif k == "call":
                self.depth += 1
                self.run(self.procs[st[1]]["body"])
                self.depth -= 1
            else:
                raise ValueError(k)
            # range statistic (after every statement that wrote)
            if k in ("set", "op", "floor"):
                self.maxraw = max(self.maxraw, abs(self.v[st[1] if k in ("set", "floor") else st[2]]))


# ---------------------------------------------------------------------------
# static checks: definite assignment (a read of a variable that no path has written) and the variable inventory
# ---------------------------------------------------------------------------
def check_defined(name, defined, procs=None, _memo=None, errors=None):
    procs = procs or PROCS
    _memo = {} if _memo is None else _memo
    errors = [] if errors is None else errors
    key = (name, frozenset(defined))
    if key in _memo:
        return _memo[key], errors
    out = _walk(procs[name]["body"], set(defined), procs, _memo, errors, name)
    _memo[key] = out
    return out, errors


def _reads_cond(c):
    if c[0] == "cmp":
        return {x for x in (c[1], c[3]) if isvar(x)}
    r = set()
    for x in c[1:]:
        r |= _reads_cond(x)
    return r


def _walk(body, defined, procs, memo, errors, where):
    for st in body:
        k = st[0]
        if k == "set":
            if isvar(st[2]) and st[2] not in defined:
                errors.append("%s: read of %s before write" % (where, st[2]))
            defined.add(st[1])
        elif k == "floor":
            if st[2] not in defined:
                errors.append("%s: read of %s before write" % (where, st[2]))
            defined.add(st[1])
        elif k == "op":
            for x in (st[2], st[3]):
                if isvar(x) and x not in defined:
                    errors.append("%s: read of %s before write" % (where, x))
            defined.add(st[2])
        elif k == "if":
            for x in _reads_cond(st[1]):
                if x not in defined:
                    errors.append("%s: condition reads %s before write" % (where, x))
            a = _walk(st[2], set(defined), procs, memo, errors, where)
            b = _walk(st[3], set(defined), procs, memo, errors, where)
            defined = a & b
        elif k == "call":
            defined, _ = check_defined(st[1], defined, procs, memo, errors)
            defined = set(defined)
    return defined


def written_vars(body, procs=None, seen=None):
    procs = procs or PROCS
    seen = set() if seen is None else seen
    w = set()
    for st in body:
        k = st[0]
        if k == "set":
            w.add(st[1])
        elif k == "op":
            w.add(st[2])
        elif k == "floor":
            w.add(st[1])
        elif k == "if":
            w |= written_vars(st[2], procs, seen) | written_vars(st[3], procs, seen)
        elif k == "call":
            if st[1] not in seen:
                seen.add(st[1])
                w |= written_vars(procs[st[1]]["body"], procs, seen)
    return w


# ---------------------------------------------------------------------------
# Paradox emitter
# ---------------------------------------------------------------------------
_FLIP = {"<": ">", "<=": ">=", ">": "<", ">=": "<=", "=": "=", "!=": "!="}
_CHG = {"+": "add", "-": "subtract", "*": "multiply", "/": "divide"}


def _opnd(x):
    return ("var:" + PFX + x) if isvar(x) else fmt_lit(x)


def _emit_cond(c, ind, top, L):
    t = "\t" * ind
    k = c[0]
    if k == "cmp":
        _, a, op, b = c
        if not isvar(a):
            assert isvar(b), "literal compared with literal"
            a, op, b = b, _FLIP[op], a
        L.append("%svar:%s%s %s %s" % (t, PFX, a, op, _opnd(b)))
    elif k == "and":
        if top:
            for x in c[1:]:
                _emit_cond(x, ind, False, L)
        else:
            L.append(t + "AND = {")
            for x in c[1:]:
                _emit_cond(x, ind + 1, False, L)
            L.append(t + "}")
    elif k == "or":
        L.append(t + "OR = {")
        for x in c[1:]:
            _emit_cond(x, ind + 1, False, L)
        L.append(t + "}")
    elif k == "not":
        L.append(t + "NOT = {")
        sub = c[1]
        if sub[0] == "and":      # NOT = { a b } means NOR in Paradox: write NOT(AND(a b)) explicitly
            _emit_cond(sub, ind + 1, False, L)
        else:
            _emit_cond(sub, ind + 1, False, L)
        L.append(t + "}")
    else:
        raise ValueError(k)


def emit_body(body, ind, L):
    t = "\t" * ind
    for st in body:
        k = st[0]
        if k == "set":
            L.append("%sset_variable = { name = %s%s value = %s }" % (t, PFX, st[1], _opnd(st[2])))
        elif k == "floor":
            L.append("%sset_variable = { name = %s%s value = { value = %s floor = yes } }" % (t, PFX, st[1], _opnd(st[2])))
        elif k == "op":
            _, sym, d, b = st
            L.append("%schange_variable = { name = %s%s %s = %s }" % (t, PFX, d, _CHG[sym], _opnd(b)))
        elif k == "if":
            _, c, th, el = st
            if not th and el:
                c, th, el = ("not", c), el, []
            assert th, "empty if"
            L.append(t + "if = {")
            L.append(t + "\tlimit = {")
            _emit_cond(c, ind + 2, True, L)
            L.append(t + "\t}")
            emit_body(th, ind + 1, L)
            L.append(t + "}")
            if el:
                L.append(t + "else = {")
                emit_body(el, ind + 1, L)
                L.append(t + "}")
        elif k == "call":
            L.append("%s%s = yes" % (t, st[1] if st[1].startswith("tl_") else "tl_ae_" + st[1]))
        else:
            raise ValueError(k)


def effect_name(name):
    return name if name.startswith("tl_") else "tl_ae_" + name


def emit_proc(name, header=""):
    L = []
    if header:
        L += ["# " + h for h in header.splitlines()]
    L.append(effect_name(name) + " = {")
    emit_body(PROCS[name]["body"], 1, L)
    L.append("}")
    return "\n".join(L) + "\n"


# ===========================================================================
# THE EVALUATOR (port of tl_reference_model.evaluate / breakeven_piecewise / plausibility)
# ===========================================================================
# Conventions
#   direction dirE: 0 imports (moving side M = S, fixed side fix = B), 1 exports (M = B, fix = S); sg = +1 / -1.
#   f(B,S) = sg * 0.75 * g(M),  g(M) = clamp((fix-M)/min(M,fix), -1, 1)   (M <= 0 -> g = 1)
#       M <= fix/2: g = 1 | fix/2 <= M <= fix: g = (fix-M)/M (hyperbolic) | fix <= M <= 2 fix: g = (fix-M)/fix | M >= 2 fix: -1
#   net(M) = n0 + c (M - M0) + Gq0 - Gq(M),   c = k P0 r1,  Gq(M) = Q g(M),  Q = sg 0.75 G m P0,  n0 = k P0 (r1 - r0) V0
#   (identical to oracle net_y: G m P0 (f0 - f1) + k P0 (r1 (V0 + y) - r0 V0), y = M - M0)
#   Hyperbolic piece, M0 also hyperbolic: price term = ((Q/M0) * (fix/M)) * (M - M0)   <- the mandated fixed-point order.
NEWTON_STEPS = 10
SQRT_STEPS = 5

# ---- gq: Gq(M) = Q g(M) in the precision-preserving form ----
@proc("gq", inputs=("gM", "gQ", "fix", "fixh", "fix2"))
def _gq():
    return (IF(LE("gM", "fixh"), S("gv", "gQ"),
               IF(LT("gM", "fix"), S("gv", ("*", ("/", "gQ", "gM"), ("-", "fix", "gM"))),
                  IF(LT("gM", "fix2"), S("gv", ("*", ("/", "gQ", "fix"), ("-", "fix", "gM"))),
                     S("gv", ("*", "gQ", -1))))))


# ---- gn: normalised g(M) (unit weight; the ratio is divided last-but-one so 5 decimals suffice) ----
@proc("gn", inputs=("gM", "fix", "fixh", "fix2"))
def _gn():
    return (IF(LE("gM", "fixh"), S("gnv", 1),
               IF(LT("gM", "fix"), S("gnv", ("/", ("-", "fix", "gM"), "gM")),
                  IF(LT("gM", "fix2"), S("gnv", ("/", ("-", "fix", "gM"), "fix")),
                     S("gnv", -1)))))


# ---- netg: net(M) for any M (price term as Gq0 - Gq(M)) ----
@proc("netg", inputs=("nM", "c", "n0", "M0", "Gq0", "Q", "fix", "fixh", "fix2"))
def _netg():
    b = []
    b += S("gM", "nM") + S("gQ", "Q") + CALL("gq")
    b += S("nv", ("-", ("+", ("+", "n0", ("*", "c", ("-", "nM", "M0"))), "Gq0"), "gv"))
    return b


# ---- neth: net(M) on the hyperbolic piece (M in [fix/2, fix]); mandated order when M0 is hyperbolic too ----
@proc("neth", inputs=("nM", "c", "n0", "M0", "Gq0", "Q", "fix", "h0"))
def _neth():
    b = []
    b += S("nc", ("*", "c", ("-", "nM", "M0")))
    b += IF(EQ("h0", 1),
            S("npr", ("*", ("*", ("/", "Q", "M0"), ("/", "fix", "nM")), ("-", "nM", "M0"))),
            S("npr", ("-", "Gq0", ("*", ("/", "Q", "nM"), ("-", "fix", "nM")))))
    b += S("nv", ("+", ("+", "n0", "nc"), "npr"))
    return b


# ---- nstep: one Newton step on h(M) = M * net(M) (an exact quadratic on the hyperbolic piece), clamped to [mlo, mhi] ----
@proc("nstep", inputs=("nM", "mlo", "mhi", "c", "n0", "M0", "Gq0", "Q", "fix", "h0"))
def _nstep():
    b = []
    b += CALL("neth")
    b += S("nd", ("+", ("*", ("/", "Q", "nM"), ("/", "fix", "nM")), "c"))       # net'(M) = c + (Q/M)(fix/M)
    b += S("nsl", ("+", ("/", "nv", "nM"), "nd"))                                # h'/M = net/M + net'
    b += IF(NE("nsl", 0),
            S("ndm", ("/", "nv", "nsl")) + S("nM", ("-", "nM", "ndm")) +
            IF(LT("nM", "mlo"), S("nM", "mlo")) + IF(GT("nM", "mhi"), S("nM", "mhi")))
    return b


def PRED(n):
    return OR(AND(EQ("mode", 0), GE(n, 0)), AND(EQ("mode", 1), LT(n, 0)))


# ---- seg: one segment [segA, segB] (x-space) of the piecewise solver ----
@proc("seg", inputs=("sdone", "segA", "segB", "sMa", "sMb", "sNa", "sNb", "sreg", "sd", "mode", "c", "absc", "n0", "M0",
                     "Gq0", "Q", "absQ", "fix", "fixh", "fix2", "h0", "dirE", "pairp"))
def _seg():
    # non-hyperbolic: closed form on the linear / flat piece
    nonhyp = []
    root = []
    root += IF(EQ("sreg", 3), S("ssl", ("*", ("+", "c", ("/", "Q", "fix")), "sd")), S("ssl", ("*", "c", "sd")))
    root += IF(NE("ssl", 0),
               S("sr", ("+", "segA", ("/", ("*", "sNa", -1), "ssl"))),
               S("sr", "segA"))
    root += IF(LT("sr", "segA"), S("sr", "segA")) + IF(GT("sr", "segB"), S("sr", "segB"))
    root += S("xr", "sr") + S("xfound", 1) + S("sdone", 1)
    nonhyp += IF(PRED("sNb"), root)
    # hyperbolic piece
    hyp = []
    hyp += S("sok", 0) + S("mbb", "sMb")
    pair = []
    pair += S("rho", ("/", ("/", "absQ", "absc"), "fix"))
    z = []
    z += S("z", 1)
    for _ in range(SQRT_STEPS):
        z += S("zt", ("/", "rho", "z")) + S("z", ("*", ("+", "z", "zt"), 0.5))
    z += S("mv", ("*", "fix", "z")) + S("xv", ("*", ("-", "mv", "M0"), "sd"))
    z += IF(AND(GT("xv", "segA"), LT("xv", "segB")),
            S("nM", "mv") + CALL("neth") +
            IF(PRED("nv"), S("sok", 1) + S("mbb", "mv")))
    pair += IF(AND(GT("rho", 0.25), LT("rho", 1)), z)
    hyp += IF(PRED("sNb"), S("sok", 1), IF(EQ("pairp", 1), pair))
    # Fourier start, then NEWTON_STEPS unrolled steps
    nw = []
    nw += IF(LT("sNa", 0), S("naneg", 1), S("naneg", 0))
    nw += IF(EQ("c", 0),
             IF(OR(AND(EQ("naneg", 1), EQ("dirE", 0)), AND(EQ("naneg", 0), EQ("dirE", 1))), S("sta", 1), S("sta", 0)),
             IF(OR(AND(EQ("naneg", 1), LT("c", 0)), AND(EQ("naneg", 0), GE("c", 0))), S("sta", 1), S("sta", 0)))
    nw += IF(EQ("sta", 1), S("nM", "sMa"), S("nM", "mbb"))
    nw += IF(LT("sMa", "mbb"), S("mlo", "sMa") + S("mhi", "mbb"), S("mlo", "mbb") + S("mhi", "sMa"))
    for _ in range(NEWTON_STEPS):
        nw += CALL("nstep")
    nw += S("xr", ("*", ("-", "nM", "M0"), "sd")) + S("xfound", 1) + S("sdone", 1)
    hyp += IF(EQ("sok", 1), nw)
    b = IF(AND(EQ("sdone", 0), GT("segB", "segA")),
           IF(NE("sreg", 2), nonhyp, hyp))
    return b


# ---- setup: candidate-level quantities shared by every corner ----
@proc("setup", inputs=("P0", "B", "Sl", "V0", "r0", "r1", "k", "dirE", "sd"))
def _setup():
    b = []
    b += IF(EQ("dirE", 0), S("sgn", 1), S("sgn", -1))
    b += IF(EQ("dirE", 0), S("fix", "B") + S("M0", "Sl"), S("fix", "Sl") + S("M0", "B"))
    b += S("fixh", ("*", "fix", 0.5)) + S("fix2", ("*", "fix", 2))
    b += S("kp", ("*", "k", "P0"))
    b += S("c", ("*", "kp", "r1"))
    b += IF(LT("c", 0), S("absc", ("*", "c", -1)), S("absc", "c"))
    b += S("dr", ("-", "r1", "r0"))
    b += S("n0", ("*", ("*", "kp", "dr"), "V0"))
    b += IF(LT("n0", 0), S("mode", 0),
            IF(AND(EQ("V0", 0), GT("sd", 0)), S("mode", 0), S("mode", 1)))
    # search limit X (oracle solve_limit): rise 10 x max(V0, B, S, 1); fall V0
    b += S("xm", 1)
    b += IF(GT("V0", "xm"), S("xm", "V0")) + IF(GT("B", "xm"), S("xm", "B")) + IF(GT("Sl", "xm"), S("xm", "Sl"))
    b += IF(GT("sd", 0), S("bigx", ("*", "xm", 10)), S("bigx", "V0"))
    b += S("MX", ("+", "M0", ("*", "bigx", "sd")))
    b += IF(AND(GE("M0", "fixh"), LT("M0", "fix")), S("h0", 1), S("h0", 0))
    return b


# ---- prep: per-corner weights ----
@proc("prep", inputs=("sG", "sm", "P0", "sgn", "M0", "MX", "fix", "fixh", "fix2", "c", "mode", "dirE"))
def _prep():
    b = []
    b += S("W", ("*", ("*", "sG", "sm"), "P0"))
    b += S("absQ", ("*", "W", 0.75))
    b += S("Q", ("*", "absQ", "sgn"))
    b += S("gM", "M0") + S("gQ", "Q") + CALL("gq") + S("Gq0", "gv")
    b += S("gM", "MX") + S("gQ", "Q") + CALL("gq") + S("GqX", "gv")
    b += IF(AND(GT("absQ", 0),
                OR(AND(EQ("dirE", 0), EQ("mode", 0), LT("c", 0)), AND(EQ("dirE", 1), EQ("mode", 1), GT("c", 0)))),
            S("pairp", 1), S("pairp", 0))
    return b


# ---- solve: first root x > 0 of net = 0 for one corner (sG, sm) ----
@proc("solve", inputs=("sG", "sm", "P0", "V0", "sd", "mode", "n0", "c", "M0", "MX", "bigx", "fix", "fixh", "fix2", "sgn",
                       "h0", "dirE", "absc"))
def _solve():
    b = []
    b += CALL("prep")
    b += S("xr", 0) + S("xfound", 0) + S("sdone", 0) + S("v0sp", 0)
    # SPEC-READING SR7: V0 = 0 in 'req' mode (s = +1), net(0) = 0 trivially; the oracle asks whether net(1e-6) >= 0, i.e. the sign of
    # the slope of net at x = 0+ (1e-6 is not representable): slope in the region M0 enters when moving up (V0 = 0 -> sd = +1).
    eps = []
    eps += S("sl0", "c")
    eps += IF(AND(GE("M0", "fixh"), LT("M0", "fix")), S("sl0", ("+", "c", ("*", ("/", "Q", "M0"), ("/", "fix", "M0")))),
              IF(AND(GE("M0", "fix"), LT("M0", "fix2")), S("sl0", ("+", "c", ("/", "Q", "fix")))))
    eps += IF(GE("sl0", 0), S("xr", 0) + S("xfound", 1) + S("sdone", 1), S("v0sp", 1))
    b += IF(AND(EQ("mode", 0), GE("n0", 0)), eps)
    rest = []
    # boundaries (traversal order), breakpoints clamped into [M0, MX] (zero-width slots are skipped)
    rest += S("bM0", "M0") + S("bX0", 0) + S("bN0", "n0")
    rest += S("bM4", "MX") + S("bg4", "GqX")
    for j in (1, 2, 3):
        pos_bp = {1: ("fixh", "Q"), 2: ("fix", 0), 3: ("fix2", ("*", "Q", -1))}[j]
        neg_bp = {1: ("fix2", ("*", "Q", -1)), 2: ("fix", 0), 3: ("fixh", "Q")}[j]
        pos = IF(LE(pos_bp[0], "M0"), S("bM%d" % j, "M0") + S("bg%d" % j, "Gq0"),
                 IF(GE(pos_bp[0], "MX"), S("bM%d" % j, "MX") + S("bg%d" % j, "GqX"),
                    S("bM%d" % j, pos_bp[0]) + S("bg%d" % j, pos_bp[1])))
        neg = IF(GE(neg_bp[0], "M0"), S("bM%d" % j, "M0") + S("bg%d" % j, "Gq0"),
                 IF(LE(neg_bp[0], "MX"), S("bM%d" % j, "MX") + S("bg%d" % j, "GqX"),
                    S("bM%d" % j, neg_bp[0]) + S("bg%d" % j, neg_bp[1])))
        rest += IF(GT("sd", 0), pos, neg)
    for j in (1, 2, 3, 4):
        rest += S("bX%d" % j, ("*", ("-", "bM%d" % j, "M0"), "sd"))
        rest += S("bN%d" % j, ("-", ("+", ("+", "n0", ("*", "c", ("-", "bM%d" % j, "M0"))), "Gq0"), "bg%d" % j))

    def slots(regs):
        o = []
        for i in range(4):
            o += (S("segA", "bX%d" % i) + S("segB", "bX%d" % (i + 1)) + S("sMa", "bM%d" % i) + S("sMb", "bM%d" % (i + 1)) +
                  S("sNa", "bN%d" % i) + S("sNb", "bN%d" % (i + 1)) + S("sreg", regs[i]) +
                  IF(AND(EQ("v0sp", 1), EQ("segA", 0)), S("sNa", -0.00001)) + CALL("seg"))
        return o
    rest += IF(GT("sd", 0), slots((1, 2, 3, 4)), slots((4, 3, 2, 1)))
    b += IF(EQ("sdone", 0), rest)
    return b


# ---- corner: solve + the net at full volume loss (SR11, used for 'worst' in tolerance mode) ----
@proc("corner", inputs=("sG", "sm"))
def _corner():
    b = CALL("solve")
    b += S("nM", ("-", "M0", "V0")) + CALL("netg") + S("wv", "nv")
    return b


# ---- kh: treasury share k (tl_reference_model.k_share) ----
@proc("kh", inputs=("ktx", "kr0", "kP0", "kV0", "klast", "khas"))
def _kh():
    b = []
    b += S("kd", ("*", ("*", "kr0", "kP0"), "kV0"))
    b += IF(AND(NE("kr0", 0), NE("kd", 0)),
            S("kk", ("/", "ktx", "kd")) + IF(LT("kk", 0.25), S("kk", 0.25)) + IF(GT("kk", 1), S("kk", 1)) + S("kflag", 1),
            IF(EQ("khas", 1), S("kk", "klast") + S("kflag", 2), S("kk", 1) + S("kflag", 3)))
    return b


# ---- eval: the candidate evaluator ----
NHUBS = 4
CODE = dict(unknown=0, blocked=1, go=2, test=3, avoid=4)
OUTCOME = {None: 0, "pays_if": 1, "never_pays": 2, "pays_unless": 3, "pays_even_if_all_lost": 4, "pays_always": 5}


def _plaus():
    """plausibility(): outputs plaus (1..3), amb, d1, d1ok, revb, revbok (needs mode, xpok, xp, hubs)."""
    b = []
    b += S("plaus", 3) + S("amb", 0) + S("d1", 0) + S("d1ok", 0) + S("revb", 0) + S("revbok", 0)
    b += S("bestD", 0) + S("sc1", 0) + S("sc2", 0) + S("dlo", 0) + S("dhi", 0) + S("traded", 0)
    b += IF(EQ("cal", 1), S("pa", "a") + S("pu", "u"), S("pa", ("/", 1, ("*", "P0", 0.25))) + S("pu", 100))
    b += IF(AND(EQ("prod", 0), EQ("cons", 0)), S("absf", 20), S("absf", 1))
    b += IF(LT("r1", 0), S("sub", ("*", "r1", -1)), S("sub", 0))
    b += IF(GT("r1", 0), S("tar", "r1"), S("tar", 0))
    b += S("tail", ("+", ("*", "share", -1000), ("*", "shortage", 300)))
    b += S("subterm", ("*", ("*", ("*", "pu", 100), "sub"), "absf"))
    b += S("tarterm", ("*", ("*", "pu", 25), "tar"))
    b += S("n50free", 0) + S("hr50", 0)
    for h in range(1, NHUBS + 1):
        hp, hh, hf = "h%dpx" % h, "h%dhr" % h, "h%dfu" % h
        hb = []
        hb += IF(EQ("dirE", 0),
                 S("hrev", ("-", ("-", "P", hp), ("*", "r1", "P0"))),
                 S("hrev", ("-", ("-", hp, "P"), ("*", "r1", "P0"))))
        hb += S("hbun", ("*", ("*", "pa", "hrev"), "tq"))
        hb += S("hbun", ("-", ("+", "hbun", "subterm"), "tarterm"))
        hb += S("hD", ("+", "hbun", "tail"))
        hb += S("hs1", ("+", ("*", "hbun", 0.25), "tail"))
        hb += S("hs2", ("+", ("*", "hbun", 4), "tail"))
        if h == 1:
            hb += S("bestD", "hD") + S("revb", "hrev") + S("sc1", "hs1") + S("sc2", "hs2")
        else:
            hb += IF(GT("hD", "bestD"), S("bestD", "hD"))
            hb += IF(GT("hrev", "revb"), S("revb", "hrev"))
            hb += IF(GT("hs1", "sc1"), S("sc1", "hs1")) + IF(GT("hs2", "sc2"), S("sc2", "hs2"))
        hb += IF(GE("hD", 50), IF(EQ(hf, 0), S("n50free", ("+", "n50free", 1)) + S("hr50", ("+", "hr50", hh))))
        b += IF(GE("nh", h), hb)
    anyhub = []
    anyhub += S("d1", "bestD") + S("d1ok", 1) + S("revbok", 1)
    anyhub += IF(LT("sc1", "sc2"), S("dlo", "sc1") + S("dhi", "sc2"), S("dlo", "sc2") + S("dhi", "sc1"))
    anyhub += IF(GT("V0", 0), S("traded", 1), S("traded", 0))
    req = []
    req += IF(LE("revb", 0), S("plaus", 3),
              IF(AND(EQ("cal", 0), LT("dlo", 50), GE("dhi", 50)), S("plaus", 2) + S("amb", 1),
                 IF(LT("bestD", 25), S("plaus", 3),
                    IF(GE("bestD", 50),
                       IF(EQ("n50free", 0), S("plaus", 2),
                          IF(AND(EQ("xpok", 1), GE("hr50", "xp")), S("plaus", 1), S("plaus", 2))),
                       IF(EQ("traded", 1), S("plaus", 2), S("plaus", 3))))))
    req += IF(AND(EQ("amb", 0), EQ("traded", 0), EQ("plaus", 1)), S("plaus", 2))
    tol = []
    tol += IF(AND(EQ("cal", 0), LT("dlo", 25), GE("dhi", 25)), S("plaus", 2) + S("amb", 1),
              IF(AND(GE("bestD", 25), GT("revb", 0)), S("plaus", 1),
                 IF(EQ("xpok", 0), S("plaus", 1),
                    IF(GE("xp", "V0"), S("plaus", 1),
                       IF(GE("xp", "v0h"), S("plaus", 2), S("plaus", 3))))))
    tol += IF(AND(EQ("amb", 0), EQ("traded", 0), EQ("plaus", 1)), S("plaus", 2))
    anyhub += IF(EQ("mode", 0), req, tol)
    b += IF(GE("nh", 1), anyhub)
    return b


@proc("eval", inputs=("P0", "P", "B", "Sl", "V0", "r0", "r1", "k", "G1", "Gc", "G", "dirE", "verb", "sd", "valid", "owner",
                      "muted", "shortage", "tq", "share", "prod", "cons", "cal", "a", "u", "rates_known", "g_q", "stale",
                      "raise_on", "nh", "h1px", "h1hr", "h1fu", "h2px", "h2hr", "h2fu", "h3px", "h3hr", "h3fu",
                      "h4px", "h4hr", "h4fu", "gcr"))
def _eval():
    b = []
    b += CALL("setup")
    b += IF(EQ("gcr", 1), S("glo", ("*", "G", 0.9)), S("glo", ("*", "G1", 0.9)))   # oracle SR17
    b += S("ghi", ("+", ("*", "G1", 1.1), "Gc"))
    b += IF(AND(GT("B", 0), GT("Sl", 0)), S("numeric", 1), S("numeric", 0))
    b += S("xcok", 0) + S("xc", 0) + S("xpok", 0) + S("xp", 0) + S("outc", 0) + S("worst", "n0")
    b += S("dppok", 0) + S("dpp", 0)
    b += S("plaus", 0) + S("amb", 0) + S("d1", 0) + S("d1ok", 0) + S("revb", 0) + S("revbok", 0)
    b += S("ysok", 0) + S("ys", 0) + S("nets", 0)
    num = []
    # central corner (G, m = 1)
    num += S("sG", "G") + S("sm", 1) + CALL("corner") + S("xc", "xr") + S("xcok", "xfound")
    # four pessimistic corners {G_lo, G_hi} x {0.6, 1.0}
    for i, (g, m) in enumerate((("glo", 0.6), ("glo", 1), ("ghi", 0.6), ("ghi", 1)), 1):
        num += S("sG", g) + S("sm", m) + CALL("corner") + S("x%d" % i, "xr") + S("o%d" % i, "xfound") + S("w%d" % i, "wv")
    # x_p
    rq = []
    rq += IF(AND(EQ("o1", 1), EQ("o2", 1), EQ("o3", 1), EQ("o4", 1)),
             S("xpok", 1) + S("xp", "x1") + IF(GT("x2", "xp"), S("xp", "x2")) + IF(GT("x3", "xp"), S("xp", "x3")) +
             IF(GT("x4", "xp"), S("xp", "x4")))
    tl = []
    for i in (1, 2, 3, 4):
        tl += IF(EQ("o%d" % i, 1), IF(EQ("xpok", 0), S("xpok", 1) + S("xp", "x%d" % i), IF(LT("x%d" % i, "xp"), S("xp", "x%d" % i))))
    tl += S("worst", "w1") + IF(LT("w2", "worst"), S("worst", "w2")) + IF(LT("w3", "worst"), S("worst", "w3")) + IF(LT("w4", "worst"), S("worst", "w4"))
    num += IF(EQ("mode", 0), rq, tl)
    # outcome code
    num += IF(EQ("mode", 0),
              IF(EQ("xpok", 0), S("outc", 2), S("outc", 1)),
              IF(EQ("xpok", 0), IF(LT("sd", 0), S("outc", 4), S("outc", 5)), S("outc", 3)))
    # other effects: dprice at the central x* (req) or x = 0
    num += S("xe", 0) + IF(AND(EQ("mode", 0), EQ("xcok", 1)), S("xe", "xc"))
    num += S("m1", ("+", "M0", ("*", "xe", "sd")))
    num += S("gM", "M0") + CALL("gn") + S("gn0", "gnv")
    num += S("gM", "m1") + CALL("gn") + S("gn1", "gnv")
    num += S("dpp", ("*", ("-", "gn1", "gn0"), ("*", "sgn", 75))) + S("dppok", 1)
    num += S("v0h", ("*", "V0", 0.5))
    num += _plaus()
    # Stage 3 (oracle SR15): settle point of a step toward subsidy - trade grows until the trader's revenue per unit is zero.
    # g(M_s) = g(M0) - revb / (0.75 P0) (clamped at -1); M_s by the inverse of g on its piece; nets = central net there.
    st = []
    st += S("gM", "M0") + CALL("gn") + S("sg1", ("-", "gnv", ("/", "revb", ("*", "P0", 0.75))))
    st += S("sclp", 0) + IF(LT("sg1", -1), S("sg1", -1) + S("sclp", 1)) + IF(LE("M0", "fixh"), S("sclp", 1))
    st += IF(GE("sg1", 0), S("sM", ("/", "fix", ("+", "sg1", 1))), S("sM", ("*", "fix", ("-", 1, "sg1"))))
    st += S("ys", ("-", "sM", "M0")) + IF(LT("ys", 0), S("ys", 0))
    # no clamp and both ends on one piece: the precision-preserving forms (the 5-decimal g loses 0.1 % on a small revenue)
    #   hyperbolic: y = (rev M0 / (0.75 P0)) (M_s / fix);   linear: y = rev fix / (0.75 P0);   price term = G rev exactly
    st += IF(EQ("sclp", 0),
             IF(AND(GE("sg1", 0), LT("M0", "fix")),
                S("ys", ("*", ("/", ("*", "revb", "M0"), ("*", "P0", 0.75)), ("/", "sM", "fix"))),
                IF(GE("M0", "fix"), S("ys", ("/", ("*", "revb", "fix"), ("*", "P0", 0.75))))))
    st += IF(AND(EQ("sclp", 0), OR(AND(GE("sg1", 0), LT("M0", "fix")), GE("M0", "fix"))),
             S("nets", ("+", ("+", "n0", ("*", "c", "ys")), ("*", ("*", "G", "revb"), "sgn"))),
             S("sG", "G") + S("sm", 1) + CALL("prep") + S("nM", ("+", "M0", "ys")) + CALL("netg") + S("nets", "nv"))
    st += S("ysok", 1)
    num += IF(AND(GT("sd", 0), GE("nh", 1), GT("revb", 0)), st)
    b += IF(EQ("numeric", 1), num)
    # ---- unknown / blocked / posture ----
    b += S("unk", 0)
    b += IF(EQ("rates_known", 0), S("unk", 1)) + IF(EQ("g_q", 0), S("unk", 1)) + IF(EQ("stale", 1), S("unk", 1)) + IF(EQ("numeric", 0), S("unk", 1))
    b += S("blk", 0)
    b += IF(EQ("valid", 0), S("blk", 1)) + IF(EQ("owner", 0), S("blk", 1)) + IF(EQ("muted", 1), S("blk", 1))
    b += IF(AND(GT("shortage", 0), OR(AND(EQ("dirE", 0), LT("sd", 0)), AND(EQ("dirE", 1), GT("sd", 0)))), S("blk", 1))
    b += S("nofx", 0) + IF(EQ("r1", "r0"), S("nofx", 1))   # S2 2.3: an unchanged rate has no fiscal effect
    b += S("recm", 0)
    b += IF(EQ("verb", 1), S("recm", 1)) + IF(AND(EQ("verb", 2), EQ("dirE", 0)), S("recm", 1)) + IF(AND(EQ("verb", 3), EQ("raise_on", 1)), S("recm", 1))
    b += S("revs", 0)
    b += IF(AND(EQ("dirE", 1), EQ("verb", 3), GT("n0", 0), EQ("d1ok", 1), GE("d1", 25)), S("revs", 1))
    pos = []
    pos += S("pl", "plaus")
    pos += IF(EQ("amb", 1), S("posture", 4),
              IF(EQ("mode", 1),
                 IF(EQ("pl", 1), S("posture", 2), IF(EQ("pl", 2), S("posture", 3), S("posture", 4))),
                 IF(AND(EQ("xpok", 1), OR(EQ("pl", 1), EQ("pl", 2))),
                    S("posture", 3),   # SR15 rejection removed in S3 3.1.1
                    S("posture", 4))))
    b += IF(EQ("unk", 1), S("posture", 0) + S("pl", 0),
            IF(EQ("blk", 1), S("posture", 1) + S("pl", 0),
               IF(EQ("nofx", 1), S("posture", 4) + S("pl", 0), pos)))
    b += S("code", ("+", ("*", "posture", 10), "pl"))
    b += S("sc", "n0")   # S3 3.1.1: ranking score is n0 again (SR16 withdrawn)
    # 'none' bit mask for the log: 1 x_c, 2 x_p, 4 d1, 8 rev_best, 16 dprice
    b += S("nonem", 0)
    b += IF(EQ("xcok", 0), S("nonem", ("+", "nonem", 1))) + IF(EQ("xpok", 0), S("nonem", ("+", "nonem", 2)))
    b += IF(EQ("d1ok", 0), S("nonem", ("+", "nonem", 4))) + IF(EQ("revbok", 0), S("nonem", ("+", "nonem", 8)))
    b += IF(EQ("dppok", 0), S("nonem", ("+", "nonem", 16)))
    return b


@proc("solvecase", inputs=("P0", "B", "Sl", "V0", "r0", "r1", "k", "dirE", "sd", "sG", "sm"))
def _solvecase():
    return CALL("setup") + CALL("solve")


# make sure PROCS["eval"] is registered under the public effect name too
def effect_names():
    return list(PROCS)


def build_scripted_effects_text():
    """all evaluator effects, callees first."""
    order = ["gq", "gn", "netg", "neth", "nstep", "seg", "setup", "prep", "solve", "corner", "kh", "solvecase", "eval"]
    hdr = {
        "gq": "Gq(M) = Q * g(M): price potential of the moving-side value gM (g in [-1, 1]; ratio divided before the weight).\nin: gM gQ fix fixh fix2; out: gv",
        "gn": "g(M) alone (unit weight) for the displayed price change.\nin: gM fix fixh fix2; out: gnv",
        "netg": "net(M) = n0 + c (M - M0) + Gq0 - Gq(M) for any M (generic form).\nin: nM + candidate/corner scratch; out: nv",
        "neth": "net(M) on the hyperbolic piece; M0 hyperbolic too: ((Q/M0) * (fix/M)) * (M - M0) (design 3.5 order).\nin: nM; out: nv",
        "nstep": "one Newton step on h(M) = M * net(M) (exact quadratic on the hyperbolic piece), clamped to [mlo, mhi].\nin/out: nM",
        "seg": "one segment [segA, segB] of the piecewise solver (closed form on flat/linear pieces; Newton %d steps on the hyperbolic piece,\nroot pair cut at the vertex with a %d-step Newton sqrt on rho in (0.25, 1)).\nin: seg scratch; out: xr xfound sdone" % (NEWTON_STEPS, SQRT_STEPS),
        "setup": "candidate-level solver setup (sides, c, n0, mode, search limit X).\nin: P0 B S V0 r0 r1 k dirE s; out: sg fix M0 fixh fix2 c absc n0 mode bigx MX h0",
        "prep": "per-corner weights Q = sg*0.75*G*m*P0 and the price potentials at M0 and MX.\nin: sG sm; out: Q absQ Gq0 GqX pairp",
        "solve": "breakeven_piecewise for one corner: first root x > 0 of net(s x) = 0 ('req': net climbs to >= 0; 'tol': drops below 0).\nin: sG sm + setup scratch; out: xr xfound",
        "corner": "solve + net at full volume loss (y = -V0) for one corner.\nin: sG sm; out: xr xfound wv",
        "kh": "treasury share k = tx/(r0 P0 V0) clamped to [0.25, 1]; neutral: last known k else 1 ('split unverified').\nin: ktx kr0 kP0 kV0 klast khas; out: kk kflag (1 measured, 2 last known, 3 split unverified)",
        "solvecase": "self-test harness for the solver fixtures: setup + solve for one (sG, sm) corner.\nin: P0 B Sl V0 r0 r1 k dirE sd sG sm; out: xr xfound",
        "eval": "tl_adv_eval: one candidate (all five corners), port of tl_reference_model.evaluate.\nin: the tl_ae_ input scratch (see tools/tl_eval_ir.py proc 'eval' inputs); out: n0 mode xc/xcok xp/xpok outc worst dpp d1/d1ok revb/revbok plaus amb posture code recm revs glo ghi",
    }
    txt = ""
    for n in order:
        txt += emit_proc(n, hdr[n]) + "\n"
    # public alias: the candidate evaluator is tl_adv_eval
    txt = txt.replace("tl_ae_eval = {", "tl_adv_eval = {")
    return txt
