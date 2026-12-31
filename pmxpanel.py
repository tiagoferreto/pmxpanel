#!/usr/bin/env python3
"""PMxPanel: recebe os dados dos PMxMonitor por UDP, mostra o painel ao vivo e guarda as leituras.

Só usa a biblioteca padrão do Python 3.8+ (nada para instalar).

- UDP (porta 5050): cada PMxMonitor manda um JSON por segundo com o nome do remo e o "live".
- HTTP (porta 8080): o painel em http://<este-computador>:8080, atualizado ao vivo por SSE.
- SQLite (pmxpanel.db): uma linha por leitura recebida com dados do monitor.
"""

import argparse
import csv
import io
import json
import os
import queue
import re
import socket
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

VERSAO = "0.1.0"
NUM_REMOS = 10
AQUI = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(AQUI, "web")


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


# ---------------------------------------------------------------- limpeza dos pacotes

CAMPOS_NUMERICOS = ("elapsed_s", "distance_m", "pace_s", "spm", "power_w", "heart_rate", "calories",
                    "stroke_count", "workout_state_id")
CAMPOS_TEXTO = ("workout_type", "workout_state")


def _numero(v):
    """Só aceita int/float finitos (bool não conta); qualquer outra coisa vira None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


def _texto(v):
    return v if isinstance(v, str) else None


def limpar_pacote(pacote):
    """Cópia do pacote com os campos usados pelo painel e pelo banco nos tipos esperados.

    Um valor de tipo errado (por exemplo "spm": "28") vira None, em vez de derrubar o painel.
    """
    limpo = dict(pacote)
    for k in ("name", "ip", "source"):
        if k in limpo:
            limpo[k] = _texto(limpo[k])
    live = pacote.get("live")
    if isinstance(live, dict):
        live = dict(live)
        for k in CAMPOS_NUMERICOS:
            if k in live:
                live[k] = _numero(live[k])
        for k in CAMPOS_TEXTO:
            if k in live:
                live[k] = _texto(live[k])
        live["rowing"] = live.get("rowing") is True
        limpo["live"] = live
    else:
        limpo.pop("live", None)
    return limpo


# ---------------------------------------------------------------- estado de cada remo

def estado_do_remo(pacote, idade_s, limite_sem_sinal):
    """Resume um pacote do PMxMonitor no estado que o painel mostra.

    offline     : nenhum pacote há mais de `limite_sem_sinal` segundos (ou nunca chegou)
    sem_monitor : a placa está na rede, mas sem PM4/PM5 ligado (source "none")
    conectando  : PM ligado, mas ainda sem dados ao vivo
    pronto      : PM aguardando o início do treino, distância zero
    remando     : remando agora
    parado      : treino em andamento, mas sem remar
    concluido   : treino concluído/encerrado no PM
    """
    if pacote is None or idade_s is None or idade_s > limite_sem_sinal:
        return "offline"
    if pacote.get("source") in (None, "none"):
        return "sem_monitor"
    live = pacote.get("live")
    if not isinstance(live, dict):
        return "conectando"
    ws = live.get("workout_state_id")
    dist = live.get("distance_m") or 0
    if ws in (10, 11, 12):
        return "concluido"
    if live.get("rowing") and (live.get("spm") or 0) > 0:
        return "remando"
    if ws in (0, 13) and dist <= 0:
        return "pronto"
    return "parado"


def numero_no_nome(nome):
    """'remo-03' -> 3. Só vale de 1 a NUM_REMOS."""
    m = re.search(r"(\d+)$", nome or "")
    if not m:
        return None
    n = int(m.group(1))
    return n if 1 <= n <= NUM_REMOS else None


class Painel:
    """Guarda o último pacote de cada remo e decide em que posição da grade ele aparece."""

    def __init__(self, ordem_fixa=None, limite_sem_sinal=5.0, banco=None):
        self.lock = threading.Lock()
        self.ultimo = {}       # nome -> (pacote, recebido_em monotônico, endereço)
        self.posicoes = {}     # nome -> posição 1..10
        self.ordem_fixa = [n.strip().lower() for n in (ordem_fixa or []) if n.strip()]
        self.limite = limite_sem_sinal
        self.banco = banco
        self.versao = 0        # muda a cada pacote, para o SSE saber que há novidade
        for i, nome in enumerate(self.ordem_fixa[:NUM_REMOS]):
            self.posicoes[nome] = i + 1
        if banco and not self.ordem_fixa:
            for nome, pos in banco.posicoes_salvas().items():
                if 1 <= pos <= NUM_REMOS and pos not in self.posicoes.values():
                    self.posicoes[nome] = pos

    def _posicao_para(self, nome):
        if nome in self.posicoes:
            return self.posicoes[nome]
        if self.ordem_fixa:
            return None  # com ordem fixa, quem não está na lista não aparece
        ocupadas = set(self.posicoes.values())
        n = numero_no_nome(nome)
        if n and n not in ocupadas:
            pos = n
        else:
            livres = [p for p in range(1, NUM_REMOS + 1) if p not in ocupadas]
            if not livres:
                return None
            pos = livres[0]
        self.posicoes[nome] = pos
        if self.banco:
            self.banco.salvar_posicao(nome, pos)
        return pos

    def receber(self, pacote, endereco):
        pacote = limpar_pacote(pacote)
        nome = (pacote.get("name") or endereco[0]).strip().lower() or endereco[0]
        with self.lock:
            novo = nome not in self.ultimo
            self.ultimo[nome] = (pacote, time.monotonic(), endereco)
            pos = self._posicao_para(nome)
            self.versao += 1
        if novo:
            log("remo %s (%s) na posição %s" % (nome, endereco[0], pos if pos else "nenhuma (grade cheia)"))
        return nome

    def snapshot(self):
        agora = time.monotonic()
        with self.lock:
            por_pos = {pos: nome for nome, pos in self.posicoes.items()}
            remos = []
            for pos in range(1, NUM_REMOS + 1):
                nome = por_pos.get(pos)
                pacote, recebido, endereco = self.ultimo.get(nome, (None, None, None))
                idade = (agora - recebido) if recebido is not None else None
                estado = estado_do_remo(pacote, idade, self.limite)
                live = (pacote or {}).get("live") if estado != "offline" else None
                live = live if isinstance(live, dict) else {}
                remos.append({
                    "posicao": pos,
                    "nome": nome,
                    "ip": (pacote or {}).get("ip") or (endereco[0] if endereco else None),
                    "estado": estado,
                    "idade_s": round(idade, 1) if idade is not None else None,
                    "distancia_m": live.get("distance_m"),
                    "ritmo_s": live.get("pace_s"),
                    "voga_spm": live.get("spm"),
                    "tempo_s": live.get("elapsed_s"),
                    "potencia_w": live.get("power_w"),
                    "fc_bpm": live.get("heart_rate"),
                    "treino": live.get("workout_type"),
                })
            fora_da_grade = sorted(n for n in self.ultimo if n not in self.posicoes)
            return {"remos": remos, "fora_da_grade": fora_da_grade,
                    "agora": datetime.now().isoformat(timespec="seconds"), "versao": self.versao}


# ---------------------------------------------------------------- banco de dados

ESQUEMA = """
CREATE TABLE IF NOT EXISTS leituras (
  id            INTEGER PRIMARY KEY,
  recebido_em   TEXT    NOT NULL,   -- hora do computador, ISO 8601 com fuso
  remo          TEXT    NOT NULL,   -- nome do PMxMonitor
  ip            TEXT,
  fonte         TEXT,               -- usb | ble
  estado        TEXT,               -- remando, parado, pronto, concluido, conectando
  tempo_s       REAL,
  distancia_m   REAL,
  ritmo_s       REAL,               -- por 500 m
  voga_spm      INTEGER,
  potencia_w    INTEGER,
  fc_bpm        INTEGER,
  calorias      INTEGER,
  remadas       INTEGER,
  treino        TEXT,
  estado_treino TEXT,
  pacote        TEXT                -- JSON completo recebido, para consultas futuras
);
CREATE INDEX IF NOT EXISTS leituras_remo_hora ON leituras (remo, recebido_em);
CREATE TABLE IF NOT EXISTS remos (
  nome    TEXT PRIMARY KEY,
  posicao INTEGER NOT NULL
);
"""

COLUNAS_CSV = ["recebido_em", "remo", "ip", "fonte", "estado", "tempo_s", "distancia_m", "ritmo_s",
               "voga_spm", "potencia_w", "fc_bpm", "calorias", "remadas", "treino", "estado_treino"]


class Banco:
    """SQLite com uma thread só para gravar: os pacotes entram numa fila e vão em lote a cada segundo."""

    def __init__(self, caminho):
        self.caminho = caminho
        self.fila = queue.Queue()
        self.gravadas = 0
        con = self._conectar()
        con.executescript(ESQUEMA)
        con.commit()
        con.close()
        self.thread = threading.Thread(target=self._gravador, name="banco", daemon=True)
        self.thread.start()

    def _conectar(self):
        con = sqlite3.connect(self.caminho, timeout=10)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        return con

    def posicoes_salvas(self):
        con = self._conectar()
        try:
            return dict(con.execute("SELECT nome, posicao FROM remos").fetchall())
        finally:
            con.close()

    def salvar_posicao(self, nome, pos):
        self.fila.put(("posicao", (nome, pos)))

    def guardar(self, nome, pacote, endereco, estado):
        bruto = pacote
        pacote = limpar_pacote(pacote)
        live = pacote.get("live")
        if not isinstance(live, dict):
            return  # só guarda pacotes com dados do monitor
        linha = (
            datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds"),
            nome, pacote.get("ip") or endereco[0], pacote.get("source"), estado,
            live.get("elapsed_s"), live.get("distance_m"), live.get("pace_s"), live.get("spm"),
            live.get("power_w"), live.get("heart_rate"), live.get("calories"), live.get("stroke_count"),
            live.get("workout_type"), live.get("workout_state"),
            json.dumps(bruto, ensure_ascii=False, separators=(",", ":")),
        )
        self.fila.put(("leitura", linha))

    def _gravador(self):
        con = self._conectar()
        while True:
            itens = [self.fila.get()]
            fim = time.monotonic() + 1.0
            while time.monotonic() < fim:
                try:
                    itens.append(self.fila.get(timeout=max(0.0, fim - time.monotonic())))
                except queue.Empty:
                    break
            leituras = [d for t, d in itens if t == "leitura"]
            posicoes = [d for t, d in itens if t == "posicao"]
            try:
                if leituras:
                    con.executemany(
                        "INSERT INTO leituras (recebido_em, remo, ip, fonte, estado, tempo_s, distancia_m,"
                        " ritmo_s, voga_spm, potencia_w, fc_bpm, calorias, remadas, treino, estado_treino,"
                        " pacote) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", leituras)
                if posicoes:
                    con.executemany("INSERT OR REPLACE INTO remos (nome, posicao) VALUES (?,?)", posicoes)
                con.commit()
                self.gravadas += len(leituras)
            except sqlite3.Error as e:
                log("erro ao gravar no banco: %s" % e)

    def exportar_csv(self, remo=None, desde=None, ate=None):
        sql = "SELECT %s FROM leituras WHERE 1=1" % ", ".join(COLUNAS_CSV)
        args = []
        if remo:
            sql += " AND remo = ?"
            args.append(remo.lower())
        if desde:
            sql += " AND recebido_em >= ?"
            args.append(desde)
        if ate:
            sql += " AND recebido_em < ?"
            args.append(ate)
        sql += " ORDER BY id"
        con = self._conectar()
        try:
            for linha in con.execute(sql, args):
                yield linha
        finally:
            con.close()


# ---------------------------------------------------------------- UDP

def abrir_udp(porta):
    """Abre a porta UDP já no início, para um erro (porta em uso) aparecer antes do painel subir.

    Sem SO_REUSEADDR: uma segunda cópia do programa na mesma porta falha, em vez de dividir os pacotes.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("0.0.0.0", porta))
    except OSError:
        sock.close()
        raise
    return sock


def escutar_udp(sock, painel, banco, contadores):
    log("escutando UDP na porta %d" % sock.getsockname()[1])
    while True:
        try:
            dados, endereco = sock.recvfrom(4096)
        except OSError as e:  # ex.: ICMP "porta inalcançável" no Windows; não para de escutar
            log("erro no UDP: %s" % e)
            time.sleep(0.1)
            continue
        try:
            pacote = json.loads(dados.decode("utf-8"))
            if not isinstance(pacote, dict):
                raise ValueError("não é um objeto JSON")
        except (UnicodeDecodeError, ValueError) as e:
            contadores["invalidos"] += 1
            if contadores["invalidos"] <= 5:
                log("pacote inválido de %s: %s" % (endereco[0], e))
            continue
        contadores["recebidos"] += 1
        try:
            nome = painel.receber(pacote, endereco)
            if banco:
                banco.guardar(nome, pacote, endereco, estado_do_remo(limpar_pacote(pacote), 0, 1))
        except Exception as e:  # um pacote estranho nunca pode parar a recepção dos outros remos
            contadores["invalidos"] += 1
            log("erro ao tratar pacote de %s: %r" % (endereco[0], e))


# ---------------------------------------------------------------- HTTP

def criar_handler(painel, banco):
    class Handler(BaseHTTPRequestHandler):
        server_version = "PMxPanel/" + VERSAO

        def log_message(self, fmt, *args):
            pass  # sem uma linha por requisição no terminal

        def _enviar(self, codigo, tipo, corpo, extra=None):
            self.send_response(codigo)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(corpo)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(corpo)

        def do_GET(self):
            url = urlparse(self.path)
            if url.path in ("/", "/index.html"):
                with open(os.path.join(WEB, "index.html"), "rb") as f:
                    self._enviar(200, "text/html; charset=utf-8", f.read())
            elif url.path == "/api/estado":
                corpo = json.dumps(painel.snapshot(), ensure_ascii=False).encode("utf-8")
                self._enviar(200, "application/json; charset=utf-8", corpo)
            elif url.path == "/eventos":
                self._sse()
            elif url.path == "/api/leituras.csv":
                self._csv(parse_qs(url.query))
            else:
                self._enviar(404, "text/plain; charset=utf-8", "não encontrado".encode("utf-8"))

        def _sse(self):
            """Server-Sent Events: manda o estado da grade a cada segundo (e logo que chega pacote)."""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            ultima_versao, ultimo_envio = -1, 0.0
            try:
                self.wfile.write(b"retry: 2000\n\n")
                while True:
                    agora = time.monotonic()
                    if painel.versao != ultima_versao or agora - ultimo_envio >= 1.0:
                        snap = painel.snapshot()
                        ultima_versao, ultimo_envio = snap["versao"], agora
                        dados = json.dumps(snap, ensure_ascii=False, separators=(",", ":"))
                        self.wfile.write(("data: %s\n\n" % dados).encode("utf-8"))
                        self.wfile.flush()
                    time.sleep(0.2)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass  # navegador fechou a página

        def _csv(self, q):
            if not banco:
                self._enviar(404, "text/plain; charset=utf-8", "banco desligado".encode("utf-8"))
                return
            remo = (q.get("remo") or [None])[0]
            desde = (q.get("desde") or [None])[0]
            ate = (q.get("ate") or [None])[0]
            buf = io.StringIO()
            w = csv.writer(buf, delimiter=";")
            w.writerow(COLUNAS_CSV)
            for linha in banco.exportar_csv(remo, desde, ate):
                w.writerow(linha)
            corpo = buf.getvalue().encode("utf-8-sig")  # BOM: o Excel abre os acentos certos
            nome = "pmxpanel-%s.csv" % datetime.now().strftime("%Y%m%d-%H%M")
            self._enviar(200, "text/csv; charset=utf-8", corpo,
                         {"Content-Disposition": 'attachment; filename="%s"' % nome})

    return Handler


def ip_principal():
    """IP desta máquina na rede local (o que vai na configuração dos PMxMonitor), ou None sem rede."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # não envia nada; só descobre a interface de saída
        ip = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    return None if ip.startswith("127.") else ip


def ips_locais():
    ips = {ip_principal()} - {None}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    ips.discard("127.0.0.1")
    return sorted(ips)


def main(argv=None):
    p = argparse.ArgumentParser(description="PMxPanel: painel ao vivo dos PMxMonitor")
    p.add_argument("--porta-udp", type=int, default=5050, help="porta onde os PMxMonitor enviam (padrão 5050)")
    p.add_argument("--porta-web", type=int, default=8080, help="porta do painel no navegador (padrão 8080)")
    p.add_argument("--banco", default=os.path.join(AQUI, "pmxpanel.db"),
                   help="arquivo SQLite (padrão pmxpanel.db ao lado do programa)")
    p.add_argument("--sem-banco", action="store_true", help="não guarda as leituras")
    p.add_argument("--remos", default="",
                   help="ordem fixa da grade, nomes separados por vírgula (ex.: remo-01,remo-02,...)")
    p.add_argument("--sem-sinal", type=float, default=5.0,
                   help="segundos sem pacote até o remo aparecer como sem sinal (padrão 5)")
    a = p.parse_args(argv)

    banco = None if a.sem_banco else Banco(a.banco)
    painel = Painel(a.remos.split(",") if a.remos else None, a.sem_sinal, banco)
    contadores = {"recebidos": 0, "invalidos": 0}

    try:
        sock = abrir_udp(a.porta_udp)
    except OSError as e:
        print("Não consegui abrir a porta UDP %d: %s" % (a.porta_udp, e), file=sys.stderr)
        print("Outro programa (ou outra cópia do PMxPanel) já está usando essa porta?", file=sys.stderr)
        return 1
    try:
        http = ThreadingHTTPServer(("0.0.0.0", a.porta_web), criar_handler(painel, banco))
    except OSError as e:
        sock.close()
        print("Não consegui abrir a porta web %d: %s" % (a.porta_web, e), file=sys.stderr)
        return 1
    threading.Thread(target=escutar_udp, args=(sock, painel, banco, contadores), name="udp", daemon=True).start()
    http.daemon_threads = True

    print("PMxPanel %s" % VERSAO)
    if banco:
        print("  banco de dados: %s" % os.path.abspath(a.banco))
    ips = ips_locais()
    print("  IP para a configuração dos PMxMonitor: %s" % (", ".join(ips) if ips else "(não encontrei)"))
    print("  painel: http://localhost:%d" % a.porta_web)
    for ip in ips:
        print("          http://%s:%d" % (ip, a.porta_web))
    print("  Ctrl+C para sair\n", flush=True)
    try:
        http.serve_forever()
    except KeyboardInterrupt:
        print("\nsaindo...")
    finally:
        if banco:
            time.sleep(1.2)  # dá tempo de gravar o último lote
    return 0


if __name__ == "__main__":
    sys.exit(main())
