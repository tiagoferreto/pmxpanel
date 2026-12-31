#!/usr/bin/env python3
"""PMxPanel na tela, sem navegador: o layout Compacta desenhado com Pygame.

Usa a mesma recepção UDP e o mesmo banco do pmxpanel.py. Roda num computador comum e foi pensado
para depois ir para um Raspberry Pi Zero ligado na TV: só redesenha o que mudou.

Uso:  python3 painel_tv.py --simular     (10 remos falsos, sem placas e sem gravar no banco)
      python3 painel_tv.py               (placas de verdade, porta UDP 5050)

Teclas:  F = tela cheia,  Esc = sai da tela cheia,  Q = fecha.
"""

import argparse
import io
import os
import sys
import threading
import time

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
try:
    import pygame
except ImportError:
    sys.exit("Falta o Pygame. Instale com:  python3 -m pip install pygame-ce\n"
             "(num Raspberry Pi:  sudo apt install python3-pygame)")

import pmxpanel
import simulador

AQUI = os.path.dirname(os.path.abspath(__file__))
FONTES = os.path.join(AQUI, "fontes")

# ---------------------------------------------------------------- ajustes fáceis de mudar

JANELA = (1280, 720)     # tamanho inicial da janela (dá para redimensionar)
VERIFICAR_S = 0.1        # de quanto em quanto tempo olha teclado e dados novos
ATUALIZAR_S = 0.25       # intervalo mínimo entre dois desenhos

FUNDO, CARTAO, BORDA = "#000000", "#141414", "#262626"
BRANCO, CINZA, APAGADO, CLARO = "#FFFFFF", "#A3A3A3", "#737373", "#D4D4D4"
AMARELO, AVISO = "#FACC15", "#FCD34D"

# estado -> (cor da barra, texto, cor do texto, mensagem no lugar dos dados)
ESTADOS = {
    "remando":     ("#22C55E", "remando", "#86EFAC", None),
    "parado":      ("#F59E0B", "parado", "#FCD34D", None),
    "pronto":      ("#3B82F6", "pronto", "#93C5FD", None),
    "concluido":   ("#A855F7", "concluído", "#D8B4FE", None),
    "conectando":  ("#525252", "", CINZA, "conectando ao PM"),
    "sem_monitor": ("#525252", "", CINZA, "PM desligado"),
    "offline":     ("#525252", "", CINZA, "sem sinal"),
}

ICONE_SEM_SINAL = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="{0}" height="{0}" viewBox="0 0 24 24" fill="none" '
    'stroke="#737373" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M2 2l20 20"/><path d="M8.5 16.5a5 5 0 0 1 7 0"/><path d="M5 12.9a10 10 0 0 1 5.2-2.8"/>'
    '<path d="M19 12.9a10 10 0 0 0-2.3-1.6"/><path d="M2 8.8a15 15 0 0 1 4.2-2.6"/>'
    '<path d="M22 8.8A15 15 0 0 0 11 4.6"/><path d="M12 20h.01"/></svg>')


# ---------------------------------------------------------------- dos dados para o que aparece

def fmt_ritmo(s):
    t = int(s + 0.5)
    return "%d:%02d" % (t // 60, t % 60)


def fmt_distancia(m):
    return "{:,}".format(int(m or 0)).replace(",", ".")


def montar_cartoes(remos):
    """Transforma os remos do Painel.snapshot() nos textos de cada cartão.

    Cada cartão é uma tupla: se ela não mudou, o cartão não precisa ser redesenhado.
    A classificação é por distância, entre quem tem treino em andamento ou concluído.
    """
    com_dados = [r for r in remos if r["estado"] in ("remando", "parado", "concluido")
                 and (r["distancia_m"] or 0) > 0]
    com_dados.sort(key=lambda r: -r["distancia_m"])
    classificacao = {r["posicao"]: i + 1 for i, r in enumerate(com_dados)}
    cartoes = []
    for r in remos:
        mensagem = ESTADOS[r["estado"]][3]
        if r["estado"] == "offline" and not r["nome"]:
            mensagem = "aguardando"
        remando = r["estado"] == "remando"
        cartoes.append((
            r["posicao"], r["nome"] or "", r["estado"], classificacao.get(r["posicao"], 0), mensagem,
            "" if mensagem else fmt_distancia(r["distancia_m"]),
            fmt_ritmo(r["ritmo_s"]) if remando and (r["ritmo_s"] or 0) > 0 else "—",
            "%d" % r["voga_spm"] if remando and r["voga_spm"] else "—",
        ))
    return cartoes


# ---------------------------------------------------------------- desenho

class Tela:
    """Desenha o layout de 1920x1080 em qualquer tamanho, só nas partes que mudaram.

    As medidas do código são as do protótipo (1920x1080); `self.e` converte para a tela real.
    """

    def __init__(self, superficie):
        self.sup = superficie
        larg, alt = superficie.get_size()
        self.tamanho = (larg, alt)
        self.e = min(larg / 1920.0, alt / 1080.0)
        self.ox = (larg - 1920 * self.e) / 2
        self.oy = (alt - 1080 * self.e) / 2
        self._fontes, self._letras, self._fundos = {}, {}, {}
        self._icone = None
        self.cartoes = [None] * pmxpanel.NUM_REMOS
        self.topo = None
        superficie.fill(pygame.Color(FUNDO))

    # -- medidas

    def px(self, v):
        return int(round(v * self.e))

    def ret(self, x, y, larg, alt):
        """Retângulo do protótipo -> retângulo da tela (arredonda as bordas, não o tamanho)."""
        x0, y0 = int(round(self.ox + x * self.e)), int(round(self.oy + y * self.e))
        x1, y1 = int(round(self.ox + (x + larg) * self.e)), int(round(self.oy + (y + alt) * self.e))
        return pygame.Rect(x0, y0, x1 - x0, y1 - y0)

    # -- texto (cada letra é desenhada uma vez e reaproveitada)

    def fonte(self, peso, tam):
        chave = (peso, tam)
        if chave not in self._fontes:
            arq = os.path.join(FONTES, "BarlowCondensed-%s.ttf" % peso)
            f = pygame.font.Font(arq, max(6, self.px(tam)))
            self._fontes[chave] = (f, max(f.size(d)[0] for d in "0123456789"))
        return self._fontes[chave]

    def letra(self, peso, tam, cor, c):
        chave = (peso, tam, cor, c)
        img = self._letras.get(chave)
        if img is None:
            img = self.fonte(peso, tam)[0].render(c, True, pygame.Color(cor)).convert_alpha()
            self._letras[chave] = img
        return img

    def largura(self, texto, peso, tam, fixo=False):
        f, dig = self.fonte(peso, tam)
        return sum(dig if fixo and c in "0123456789" else f.size(c)[0] for c in texto)

    def texto(self, texto, x, base, peso, tam, cor, alinhar="esq", espaco=0, fixo=False):
        """Escreve com a linha de base em `base` (px da tela). Devolve o x final.

        `fixo`: algarismos todos com a mesma largura, para o número não "tremer" ao mudar.
        """
        f, dig = self.fonte(peso, tam)
        if alinhar != "esq":
            larg = self.largura(texto, peso, tam, fixo)
            x = x - larg if alinhar == "dir" else x - larg // 2
        y = base - f.get_ascent()
        for c in texto:
            img = self.letra(peso, tam, cor, c)
            passo = dig if fixo and c in "0123456789" else img.get_width()
            self.sup.blit(img, (x + (passo - img.get_width()) // 2, y))
            x += passo + espaco
        return x

    def cortar(self, texto, peso, tam, maximo):
        if self.largura(texto, peso, tam) <= maximo:
            return texto
        while texto and self.largura(texto + "…", peso, tam) > maximo:
            texto = texto[:-1]
        return texto + "…"

    # -- partes fixas

    def fundo_cartao(self, tam, barra, lider):
        """Cartão vazio (borda, barra colorida e cantos), guardado pronto para copiar."""
        chave = (tam, barra, lider)
        if chave not in self._fundos:
            k = 3  # desenha maior e reduz, para os cantos ficarem lisos
            larg, alt = tam[0] * k, tam[1] * k

            def p(v):
                return max(1, int(round(v * self.e * k)))
            s = pygame.Surface((larg, alt))
            s.fill(pygame.Color(FUNDO))
            pygame.draw.rect(s, pygame.Color(AMARELO if lider else BORDA), (0, 0, larg, alt), border_radius=p(20))
            s.set_clip((0, 0, larg, p(14)))
            pygame.draw.rect(s, pygame.Color(barra), (0, 0, larg, alt), border_radius=p(20))
            s.set_clip(None)
            pygame.draw.rect(s, pygame.Color(CARTAO), (p(4), p(14), larg - 2 * p(4), alt - p(14) - p(4)),
                             border_radius=p(16), border_top_left_radius=p(8), border_top_right_radius=p(8))
            self._fundos[chave] = pygame.transform.smoothscale(s, tam).convert(self.sup)
        return self._fundos[chave]

    def icone(self):
        if self._icone is None:
            svg = ICONE_SEM_SINAL.format(max(8, self.px(80))).encode("ascii")
            self._icone = pygame.image.load(io.BytesIO(svg), "icone.svg").convert_alpha()
        return self._icone

    # -- cartões e topo

    def desenhar_cartao(self, cartao):
        posicao, nome, estado, lugar, mensagem, dist, ritmo, voga = cartao
        lin, col = divmod(posicao - 1, 5)
        x, y, larg, alt = 32 + col * 375.2, 124 + lin * 474, 355.2, 454
        r = self.ret(x, y, larg, alt)
        barra, rotulo, cor_rotulo, _ = ESTADOS[estado]
        lider = lugar == 1
        self.sup.blit(self.fundo_cartao(r.size, barra, lider), r.topleft)

        esq, dir_ = r.left + self.px(28), r.right - self.px(28)

        def base(v):
            return r.top + self.px(v)

        fim = self.texto("%02d" % posicao, esq, base(89.2), "Bold", 68, BRANCO)
        limite = dir_
        if lugar:
            texto_lugar = "%dº" % lugar
            self.texto(texto_lugar, dir_, base(89.2), "SemiBold", 42, AMARELO if lider else CINZA, "dir")
            limite = dir_ - self.largura(texto_lugar, "SemiBold", 42) - self.px(6)
        if nome:
            x_nome = fim + self.px(12)
            self.texto(self.cortar(nome, "Medium", 28, limite - x_nome), x_nome, base(89.2), "Medium", 28, CINZA)

        if mensagem:
            icone = self.icone()
            self.sup.blit(icone, (r.centerx - icone.get_width() // 2, base(195.4)))
            self.texto(mensagem, r.centerx, base(333.4), "SemiBold", 44, CLARO, "centro")
            return r

        fim = self.texto(dist, esq, base(194), "SemiBold", 96, AMARELO if lider else BRANCO, fixo=True)
        self.texto("m", fim + self.px(6), base(194), "SemiBold", 38, CINZA)
        self.texto("ritmo /500m", esq, base(241.6), "Medium", 28, CINZA)
        self.texto(ritmo, esq, base(319.2), "SemiBold", 80, APAGADO if ritmo == "—" else BRANCO,
                   fixo=True)
        self.texto(voga + " spm", esq, base(422.8), "Medium", 36, BRANCO, fixo=True)
        self.texto(rotulo, dir_, base(422.8), "Medium", 30, cor_rotulo, "dir")
        return r

    def desenhar_topo(self, resumo, aviso, relogio):
        r = self.ret(32, 28, 1856, 72)
        self.sup.fill(pygame.Color(FUNDO), r)
        base = r.top + self.px(56.8)
        x = self.texto("PMxPanel", r.left, base, "Bold", 52, BRANCO, espaco=self.px(1))
        x = self.texto(resumo, x + self.px(32), base, "Medium", 36, CINZA)
        if aviso:
            self.texto(aviso, x + self.px(32), base, "Medium", 32, AVISO)
        self.texto(relogio, r.right, r.top + self.px(60), "SemiBold", 60, BRANCO, "dir", fixo=True)
        return r

    def atualizar(self, cartoes, topo):
        """Redesenha só o que mudou desde a última vez. Devolve os retângulos alterados."""
        mudou = []
        if topo != self.topo:
            mudou.append(self.desenhar_topo(*topo))
            self.topo = topo
        for i, c in enumerate(cartoes):
            if c != self.cartoes[i]:
                mudou.append(self.desenhar_cartao(c))
                self.cartoes[i] = c
        return mudou


# ---------------------------------------------------------------- programa

def montar_topo(snap, porta_udp):
    """(resumo, aviso, relógio). O aviso com o IP some assim que chega o primeiro remo."""
    remando = sum(1 for r in snap["remos"] if r["estado"] == "remando")
    aviso = ""
    if snap["versao"] == 0:
        ip = pmxpanel.ip_principal()
        aviso = "aguardando os remos em %s:%d" % (ip, porta_udp) if ip else "sem rede"
    return "%d de %d remando" % (remando, pmxpanel.NUM_REMOS), aviso, time.strftime("%H:%M")


def abrir_janela(cheia):
    if cheia:
        # tamanho atual do monitor, lido antes de abrir a janela
        sup = pygame.display.set_mode(pygame.display.get_desktop_sizes()[0], pygame.FULLSCREEN)
    else:
        sup = pygame.display.set_mode(JANELA, pygame.RESIZABLE)
    pygame.mouse.set_visible(not cheia)
    return sup


def rodar(painel, porta_udp, cheia=False, segundos=0):
    """Laço principal. `segundos` > 0 fecha sozinho depois desse tempo (para testes)."""
    pygame.display.init()  # só vídeo e fontes: som e controles não são usados
    pygame.font.init()
    pygame.display.set_caption("PMxPanel")
    tela = Tela(abrir_janela(cheia))
    fim = time.monotonic() + segundos if segundos else None
    proximo = 0.0
    try:
        while fim is None or time.monotonic() < fim:
            tudo = False
            for ev in pygame.event.get():
                if ev.type == pygame.QUIT:
                    return
                if ev.type == pygame.KEYDOWN:
                    if ev.key == pygame.K_q:
                        return
                    if ev.key == pygame.K_f or (ev.key == pygame.K_ESCAPE and cheia):
                        cheia = not cheia
                        tela = Tela(abrir_janela(cheia))
                        tudo = True
                elif ev.type == pygame.VIDEOEXPOSE:
                    tudo = True  # a janela estava coberta ou minimizada
            sup = pygame.display.get_surface()
            if sup is not tela.sup or sup.get_size() != tela.tamanho:
                tela = Tela(sup)
                tudo = True
            agora = time.monotonic()
            if tudo or agora >= proximo:
                proximo = agora + ATUALIZAR_S
                snap = painel.snapshot()
                mudou = tela.atualizar(montar_cartoes(snap["remos"]), montar_topo(snap, porta_udp))
                if tudo:
                    pygame.display.flip()
                elif mudou:
                    pygame.display.update(mudou)
            time.sleep(VERIFICAR_S)
    finally:
        pygame.quit()


def main(argv=None):
    p = argparse.ArgumentParser(description="PMxPanel na tela, sem navegador (Pygame)")
    p.add_argument("--simular", action="store_true",
                   help="mostra 10 remos simulados; não grava no banco, a não ser com --banco")
    p.add_argument("--tela-cheia", action="store_true", help="já abre em tela cheia (tecla F alterna)")
    p.add_argument("--porta-udp", type=int, default=5050, help="porta onde os PMxMonitor enviam (padrão 5050)")
    p.add_argument("--banco", help="arquivo SQLite (padrão pmxpanel.db ao lado do programa)")
    p.add_argument("--sem-banco", action="store_true", help="não guarda as leituras")
    p.add_argument("--remos", default="",
                   help="ordem fixa da grade, nomes separados por vírgula (ex.: remo-01,remo-02,...)")
    p.add_argument("--sem-sinal", type=float, default=5.0,
                   help="segundos sem pacote até o remo aparecer como sem sinal (padrão 5)")
    p.add_argument("--segundos", type=float, default=0, help="fecha sozinho depois de N segundos (para testes)")
    a = p.parse_args(argv)

    try:
        sock = pmxpanel.abrir_udp(a.porta_udp)
    except OSError as e:
        print("Não consegui abrir a porta UDP %d: %s" % (a.porta_udp, e), file=sys.stderr)
        print("O pmxpanel.py ou outra cópia deste painel já está aberta?", file=sys.stderr)
        return 1

    caminho = a.banco or (None if a.simular else os.path.join(AQUI, "pmxpanel.db"))
    banco = pmxpanel.Banco(caminho) if caminho and not a.sem_banco else None
    painel = pmxpanel.Painel(a.remos.split(",") if a.remos else None, a.sem_sinal, banco)
    contadores = {"recebidos": 0, "invalidos": 0}
    threading.Thread(target=pmxpanel.escutar_udp, args=(sock, painel, banco, contadores),
                     name="udp", daemon=True).start()
    if a.simular:
        threading.Thread(target=simulador.simular, args=(("127.0.0.1", a.porta_udp),),
                         name="simulador", daemon=True).start()

    print("PMxPanel %s (tela)" % pmxpanel.VERSAO)
    print("  banco de dados: %s" % (os.path.abspath(caminho) if banco else "desligado"))
    print("  IP para a configuração dos PMxMonitor: %s" % (pmxpanel.ip_principal() or "(não encontrei)"))
    print("  F = tela cheia, Esc = sai da tela cheia, Q = fecha\n", flush=True)
    try:
        rodar(painel, a.porta_udp, a.tela_cheia, a.segundos)
    except KeyboardInterrupt:
        pass
    finally:
        if banco:
            time.sleep(1.2)  # dá tempo de gravar o último lote
    return 0


if __name__ == "__main__":
    sys.exit(main())
