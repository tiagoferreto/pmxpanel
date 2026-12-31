"""Testes do painel em Pygame, sem abrir janela: python3 -m unittest discover tests"""

import os
import socket
import sys
import tempfile
import unittest

os.environ["SDL_VIDEODRIVER"] = "dummy"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pmxpanel  # noqa: E402

try:
    import pygame
    import painel_tv
except (ImportError, SystemExit):
    pygame = None

END = ("10.0.0.1", 1)


def pacote(nome, **live):
    base = {"distance_m": 100.0, "pace_s": 110.0, "spm": 28, "rowing": True, "workout_state_id": 1}
    base.update(live)
    return {"name": nome, "ip": "10.0.0.1", "source": "usb", "live": base}


@unittest.skipIf(pygame is None, "Pygame não instalado")
class TestCartoes(unittest.TestCase):
    def test_formatos(self):
        self.assertEqual([painel_tv.fmt_ritmo(s) for s in (112.3, 119.6, 60)], ["1:52", "2:00", "1:00"])
        self.assertEqual([painel_tv.fmt_distancia(m) for m in (None, 999.9, 1240.5, 42195)],
                         ["0", "999", "1.240", "42.195"])

    def test_classificacao_e_mensagens(self):
        p = pmxpanel.Painel()
        p.receber(pacote("remo-01", distance_m=500), END)
        p.receber(pacote("remo-02", distance_m=1500.7), END)
        p.receber(pacote("remo-03", distance_m=0, rowing=False, spm=0, workout_state_id=0), END)
        p.receber(pacote("remo-04", distance_m=900, rowing=False, spm=0), END)
        p.receber({"name": "remo-05", "source": "none"}, END)
        p.receber(pacote("remo-06", spm="28", pace_s=None, distance_m=None), END)  # tipos errados
        c = painel_tv.montar_cartoes(p.snapshot()["remos"])
        self.assertEqual([x[3] for x in c[:6]], [3, 1, 0, 2, 0, 0])
        self.assertEqual(c[1][5:], ("1.500", "1:50", "28"))
        self.assertEqual(c[3][5:], ("900", "—", "—"))
        self.assertEqual((c[4][4], c[6][4]), ("PM desligado", "aguardando"))

    def test_aviso_so_ate_o_primeiro_pacote(self):
        p = pmxpanel.Painel()
        self.assertNotEqual(painel_tv.montar_topo(p.snapshot(), 5050)[1], "")
        p.receber(pacote("remo-01"), END)
        self.assertEqual(painel_tv.montar_topo(p.snapshot(), 5050)[:2], ("1 de 10 remando", ""))


@unittest.skipIf(pygame is None, "Pygame não instalado")
class TestDesenho(unittest.TestCase):
    def setUp(self):
        pygame.display.init()
        pygame.font.init()
        self.addCleanup(pygame.quit)

    def test_so_redesenha_o_que_mudou(self):
        """O desenho parcial tem de ficar igual ao desenho completo, em vários tamanhos de tela."""
        for tamanho in ((1920, 1080), (1366, 768), (1024, 768), (640, 360)):
            sup = pygame.display.set_mode(tamanho)
            tela = painel_tv.Tela(sup)
            p = pmxpanel.Painel()
            for n in range(1, 11):
                p.receber(pacote("remo-%02d" % n, distance_m=12345 - n), END)
            topo = ("10 de 10 remando", "aviso", "10:00")
            self.assertEqual(len(tela.atualizar(painel_tv.montar_cartoes(p.snapshot()["remos"]), topo)), 11)
            self.assertEqual(tela.atualizar(painel_tv.montar_cartoes(p.snapshot()["remos"]), topo), [])
            p.receber(pacote("remo-03", distance_m=8, rowing=False, spm=0), END)
            topo = ("9 de 10 remando", "", "1:00")
            cartoes = painel_tv.montar_cartoes(p.snapshot()["remos"])
            mudou = tela.atualizar(cartoes, topo)
            self.assertTrue(all(sup.get_rect().contains(r) for r in mudou))
            parcial = pygame.image.tostring(sup, "RGB")
            painel_tv.Tela(sup).atualizar(cartoes, topo)
            self.assertEqual(parcial, pygame.image.tostring(sup, "RGB"))

    def test_programa_com_simulador(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        porta = s.getsockname()[1]
        s.close()
        db = os.path.join(tempfile.mkdtemp(), "t.db")
        rc = painel_tv.main(["--simular", "--porta-udp", str(porta), "--banco", db, "--segundos", "2.5"])
        self.assertEqual(rc, 0)
        linhas = list(pmxpanel.Banco(db).exportar_csv())
        self.assertGreaterEqual(len(linhas), 16)  # 8 remos com dados, pelo menos 2 segundos


if __name__ == "__main__":
    unittest.main()
