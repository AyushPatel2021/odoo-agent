"""Run: python3 tests/test_try_rule_fill.py
try: when the module refuses try's record with its own rule (an IT asset needs an IT category), the second create fills
the empty fields the model's @api.constrains methods check: a link takes the module's own record of the comodel first
(its IT categories), a text gets a fresh value each time (a serial number must be unique).
"""
import os
import _isolate  # noqa: F401  first: never the live state of this machine (tests/_isolate.py)

HERE = os.path.dirname(os.path.abspath(__file__))


class Rec:
    def __init__(self, i):
        self.id = i

    def __getitem__(self, s):
        return self

    def __bool__(self):
        return bool(self.id)


class F:
    def __init__(self, name, type, comodel=None, store=True, compute=None):
        self.name, self.type, self.comodel_name, self.store, self.compute, self.domain = name, type, comodel, store, compute, None


def check(m):
    pass


check._constrains = ("is_it_asset", "category_id", "serial_no", "total")


class M:
    _constraint_methods = [check]
    _fields = {"is_it_asset": F("is_it_asset", "boolean"), "category_id": F("category_id", "many2one", "x.category"),
               "serial_no": F("serial_no", "char"), "total": F("total", "float", compute="_c")}


ns = {"env": {}, "ours": lambda model: Rec(7) if model == "x.category" else Rec(0)}
exec(open(os.path.join(HERE, "..", "odoo_agent", "try_domain.py")).read(), ns)
asked = []
link = lambda c, d: asked.append(c) or Rec(3)  # noqa: E731
plain = lambda f: "Try"  # noqa: E731
got = ns["rule_fill"](M, {"is_it_asset": True}, link, plain)
assert got["category_id"] == 7 and not asked, got                    # the module's own category, not any category
assert got["serial_no"].startswith("Try ") and got["serial_no"] != ns["rule_fill"](M, {}, link, plain)["serial_no"]
assert "is_it_asset" not in got and "total" not in got                # set already / computed
assert ns["rule_fill"](M, {"category_id": 1, "serial_no": "S1"}, link, plain) == {}
ns["ours"] = lambda model: Rec(0)                                      # no data of its own: any matching record
assert ns["rule_fill"](M, {}, link, plain)["category_id"] == 3 and asked == ["x.category"]
check._constrains = lambda model: ("category_id",)                     # 17+: a callable list of names
assert set(ns["rule_fill"](M, {}, link, plain)) == {"category_id"}
print("ok")
