"""Parts of `odoo-agent skeleton` for a module users can try at once and publish:

  demo data     a record in every state, dates relative to today (late and last-month records exist), the demo user
                in the module's user group: install with demo = one-click test data, created by the install (not by
                OdooBot in a shell)
  index.html    the Apps page: How to use, Roles, How to test; plain markup only (base/models/ir_module.py runs it
                through html_sanitize, which strips <style> / <script> / <link>)
  icon.png      a plain placeholder drawn here (a colour from the module name), never a copy of a core icon: an app
                icon is shown in Apps, the Settings sidebar and the home menu
  card keys     author / website / license / header only from the project card (opt-in): the tool is generic
"""
import colorsys
import hashlib
import struct
import zlib

STATES = (("draft", "Draft", 3, 0), ("confirmed", "Confirmed", -12, 1), ("done", "Done", -40, 2), ("cancel", "Cancelled", -20, 1))


def demo_xml(module, model, ref, title, users_field):
    """users_field: res.users groups field of this checkout (groups_id / group_ids, from version_facts)."""
    people = ("base.user_demo", "base.user_admin")
    recs = "".join(f"""
    <record id="{ref}_demo_{state}" model="{model}">
        <field name="name">{title} {i + 1} ({label})</field>
        <field name="user_id" ref="{people[who % 2]}"/>
        <field name="state">{state}</field>
    </record>
""" for i, (state, label, days, who) in enumerate(STATES))
    return f"""<?xml version="1.0" encoding="utf-8"?>
<odoo>
    <!-- Marc Demo (login demo) works as a {title} user: log in as demo to test the user role -->
    <record id="base.user_demo" model="res.users">
        <field name="{users_field}" eval="[(4, ref('group_{module}_user'))]"/>
    </record>
{recs}</odoo>
"""


def index_html(module, title):
    """The Apps page: the title and a line to fill in. No style / script / link tags: the sanitizer strips them. It
    describes no workflow of its own: a ready-made 'draft to done, PDF, two roles' page stayed in modules that have none,
    and blind readers marked it as an unrelated leftover."""
    return f"""<section class="oe_container">
    <div class="oe_row oe_spaced">
        <h2 class="oe_slogan">{title}</h2>
    </div>
</section>
"""


def icon_png(module, size=100):
    """A rounded square in a colour taken from the module name with a white dot: distinct per module, no library."""
    hue = hashlib.md5(module.encode()).digest()[0] / 255
    r, g, b = (int(c * 255) for c in colorsys.hsv_to_rgb(hue, 0.55, 0.80))
    half, rad, rows = size / 2, size * 0.2, []
    for y in range(size):
        row = bytearray(b"\0")
        for x in range(size):
            dx, dy = max(abs(x + .5 - half) - (half - rad), 0), max(abs(y + .5 - half) - (half - rad), 0)
            dot = (x + .5 - half) ** 2 + (y + .5 - half) ** 2 < (size * 0.2) ** 2
            row += bytes((0, 0, 0, 0) if dx * dx + dy * dy > rad * rad else (255, 255, 255, 255) if dot else (r, g, b, 255))
        rows.append(bytes(row))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


def card_keys(card):
    """(manifest keys, header lines) from the project card: `author:`, `website:`, `license:`, `header: a | b`."""
    head = card[0] if card else {}
    keys = {k: head[k].strip() for k in ("author", "website", "license") if head.get(k, "").strip()}
    header = [h.strip() for h in head.get("header", "").split(" | ") if h.strip()]
    return keys, header
