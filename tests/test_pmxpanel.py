"""Testes rápidos do PMxPanel (só biblioteca padrão): python3 -m unittest discover tests"""

import json
import os
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pmxpanel  # noqa: E402


def pacote(nome, **live):
    p = {"name": nome, "ip": "10.0.0.1", "source": "usb", "state": "connected"}
    if live is not None:
        base = {"distance_m": 100.0, "pace_s": 110.0, "spm": 28, "rowing": True, "workout_state_id": 1}
        base.update(live)
        p["live"] = base
    return p


class TestEstado(unittest.TestCase):
    def test_estados(self):
        e = pmxpanel.estado_do_remo
        self.assertEqual(e(None, None, 5), "offline")
        self.assertEqual(e(pacote("a"), 6, 5), "offline")
        self.assertEqual(e({"name": "a", "source": "none"}, 0, 5), "sem_monitor")
        self.assertEqual(e({"name": "a", "source": "ble"}, 0, 5), "conectando")
        self.assertEqual(e(pacote("a"), 0, 5), "remando")
        self.assertEqual(e(pacote("a", rowing=False, spm=0), 0, 5), "parado")
        self.assertEqual(e(pacote("a", rowing=False, spm=0, distance_m=0, workout_state_id=0), 0, 5), "pronto")
        self.assertEqual(e(pacote("a", workout_state_id=10, rowing=False), 0, 5), "concluido")

    def test_posicoes(self):
        p = pmxpanel.Painel()
        end = ("10.0.0.1", 1)
        p.receber(pacote("remo-03"), end)
        p.receber(pacote("barco-azul"), end)
        p.receber(pacote("REMO-01"), end)
        self.assertEqual(p.posicoes, {"remo-03": 3, "barco-azul": 1, "remo-01": 2})
        for i in range(20):
            p.receber(pacote("extra-%d" % i), end)
        snap = p.snapshot()
        self.assertEqual(len(snap["remos"]), 10)
        self.assertEqual(len(snap["fora_da_grade"]), 13)

    def test_ordem_fixa(self):
        p = pmxpanel.Painel(["remo-b", "remo-a"])
        p.receber(pacote("remo-a"), ("10.0.0.1", 1))
        p.receber(pacote("outro"), ("10.0.0.2", 1))
        snap = p.snapshot()
        self.assertEqual(snap["remos"][1]["nome"], "remo-a")
        self.assertEqual(snap["remos"][1]["estado"], "remando")
        self.assertEqual(snap["fora_da_grade"], ["outro"])


class TestPacoteMalformado(unittest.TestCase):
    def test_tipos_errados_nao_quebram(self):
        p = pmxpanel.Painel()
        end = ("10.0.0.9", 1)
        ruim = {"name": "remo-01", "source": "usb",
                "live": {"spm": "28", "rowing": True, "distance_m": "10", "pace_s": [1], "workout_state_id": "1"}}
        p.receber(ruim, end)
        p.receber({"name": {"x": 1}, "source": 5, "live": "nada"}, end)
        snap = p.snapshot()  # não pode lançar exceção
        r1 = snap["remos"][0]
        self.assertEqual((r1["nome"], r1["voga_spm"], r1["distancia_m"]), ("remo-01", None, None))
        self.assertIn("10.0.0.9", [r["nome"] for r in snap["remos"]])
        json.dumps(snap)

    def test_limpar(self):
        l = pmxpanel.limpar_pacote({"live": {"spm": True, "pace_s": float("nan"), "power_w": 200, "rowing": "sim"}})
        self.assertEqual((l["live"]["spm"], l["live"]["pace_s"], l["live"]["power_w"], l["live"]["rowing"]),
                         (None, None, 200, False))


class TestServidor(unittest.TestCase):
    """Sobe o servidor de verdade em portas livres, manda UDP e confere painel, SSE, banco e CSV."""

    @staticmethod
    def porta_livre(tipo):
        s = socket.socket(socket.AF_INET, tipo)
        s.bind(("127.0.0.1", 0))
        porta = s.getsockname()[1]
        s.close()
        return porta

    def test_ponta_a_ponta(self):
        udp, web = self.porta_livre(socket.SOCK_DGRAM), self.porta_livre(socket.SOCK_STREAM)
        pasta = tempfile.mkdtemp()
        db = os.path.join(pasta, "t.db")
        threading.Thread(target=pmxpanel.main, daemon=True,
                         args=(["--porta-udp", str(udp), "--porta-web", str(web), "--banco", db],)).start()
        time.sleep(0.8)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.sendto(b"lixo", ("127.0.0.1", udp))
        for d in (10, 20, 30):
            s.sendto(json.dumps(pacote("remo-02", distance_m=d)).encode(), ("127.0.0.1", udp))
            time.sleep(0.1)
        s.sendto(json.dumps({"name": "remo-05", "source": "none"}).encode(), ("127.0.0.1", udp))
        time.sleep(0.3)

        estado = json.load(urllib.request.urlopen("http://127.0.0.1:%d/api/estado" % web))
        r2 = estado["remos"][1]
        self.assertEqual((r2["nome"], r2["estado"], r2["distancia_m"]), ("remo-02", "remando", 30))
        self.assertEqual(estado["remos"][4]["estado"], "sem_monitor")

        sse = urllib.request.urlopen("http://127.0.0.1:%d/eventos" % web, timeout=5)
        linha = b""
        while not linha.startswith(b"data:"):
            linha = sse.readline()
        self.assertEqual(json.loads(linha[5:])["remos"][1]["nome"], "remo-02")
        sse.close()

        html = urllib.request.urlopen("http://127.0.0.1:%d/" % web).read().decode()
        self.assertIn("PMxPanel", html)

        time.sleep(1.5)  # o gravador grava em lote a cada segundo
        con = sqlite3.connect(db)
        linhas = con.execute("SELECT remo, distancia_m FROM leituras ORDER BY id").fetchall()
        self.assertEqual(linhas, [("remo-02", 10.0), ("remo-02", 20.0), ("remo-02", 30.0)])
        self.assertEqual(dict(con.execute("SELECT nome, posicao FROM remos")), {"remo-02": 2, "remo-05": 5})
        con.close()

        csv = urllib.request.urlopen("http://127.0.0.1:%d/api/leituras.csv?remo=remo-02" % web).read()
        self.assertEqual(len(csv.decode("utf-8-sig").strip().splitlines()), 4)

        # pacote com tipos errados: painel e recepção UDP continuam funcionando
        s.sendto(json.dumps({"name": "remo-07", "source": "usb", "ip": {"a": 1},
                             "live": {"spm": "28", "rowing": True}}).encode(), ("127.0.0.1", udp))
        time.sleep(0.2)
        s.sendto(json.dumps(pacote("remo-03")).encode(), ("127.0.0.1", udp))
        time.sleep(0.3)
        estado = json.load(urllib.request.urlopen("http://127.0.0.1:%d/api/estado" % web))
        self.assertEqual(estado["remos"][2]["estado"], "remando")
        self.assertEqual(estado["remos"][6]["nome"], "remo-07")
        time.sleep(1.5)
        con = sqlite3.connect(db)
        self.assertEqual(con.execute("SELECT count(*) FROM leituras WHERE remo='remo-03'").fetchone()[0], 1)
        self.assertEqual(con.execute("SELECT count(*) FROM leituras WHERE remo='remo-07'").fetchone()[0], 1)
        con.close()

    def test_porta_udp_ocupada(self):
        ocupada = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ocupada.bind(("0.0.0.0", 0))
        try:
            porta = ocupada.getsockname()[1]
            web = self.porta_livre(socket.SOCK_STREAM)
            rc = pmxpanel.main(["--porta-udp", str(porta), "--porta-web", str(web), "--sem-banco"])
            self.assertEqual(rc, 1)
        finally:
            ocupada.close()


if __name__ == "__main__":
    unittest.main()
