"""CSC write: refused reboot (PACM) must be reported, not waited on."""
import time

import telefon_detektoru as td


class _FakeSer:
    def __init__(self, *a, **k):
        pass

    def open(self):
        pass

    def close(self):
        pass


def _run(monkeypatch, cfun_reply, swatd_reply):
    def fake_at(ser, cmd, wait=6.0, first_byte=2.5):
        c = cmd.decode().strip()
        if c in ("AT", "ATI"):
            return "AT\r\nOK\r\n"
        if c.startswith("AT+SWATD="):
            return swatd_reply
        if c == "AT+PRECONFG=2,AFG":
            return "AT+PRECONFG=2,AFG\r\n\r\n+PRECONFG:2,OK\r\n\r\nOK"
        if c == "AT+PRECONFG=1,0":
            return "AT+PRECONFG=1,0\r\n\r\n+PRECONFG:1,AFG\r\n\r\nOK"
        if c == "AT+CFUN=1,1":
            return cfun_reply
        if c == "AT+DEVCONINFO":
            return "AT+DEVCONINFO"
        return c + "\r\nOK\r\n"

    monkeypatch.setattr(td, "samsung_active_port", lambda *a, **k: "COM13")
    monkeypatch.setattr(td, "_GatedSerial", _FakeSer)
    monkeypatch.setattr(td, "_at_exchange", fake_at)
    monkeypatch.setattr(td, "samsung_at_full", lambda *a, **k: {})
    monkeypatch.setattr(td, "log_at", lambda *a, **k: None)
    monkeypatch.setattr(td, "_port_release", lambda *a, **k: None)
    monkeypatch.setattr(td.time, "sleep", lambda x: None)
    now = [time.time()]

    def fast_clock():
        now[0] += 5
        return now[0]

    monkeypatch.setattr(td.time, "time", fast_clock)
    return td.samsung_write_csc("AFG")


def test_reboot_refused_is_reported(monkeypatch):
    msg = _run(monkeypatch, "AT+CFUN=1,1\r\n\r\nERROR", "[DR]: CHANGE TO DDEXE")
    assert "AFG" in msg and "rədd etdi" in msg


def test_reboot_ok_has_no_refusal_text(monkeypatch):
    msg = _run(monkeypatch, "AT+CFUN=1,1\r\n\r\nOK", "AT+SWATD=0\r\nOK\r\n")
    assert "rədd" not in msg
