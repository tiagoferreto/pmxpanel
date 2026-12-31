#!/usr/bin/env python3
"""Simulador de PMxMonitor: manda pacotes UDP falsos, no mesmo formato das placas, para testar o PMxPanel.

Uso:  python3 simulador.py                      (10 remos para 127.0.0.1:5050)
      python3 simulador.py --destino 192.168.0.10:5050 --remos 6

Para mostrar todos os estados do painel:
  remo-04 para de remar de vez em quando (parado), remo-06 só começa depois de 15 s (pronto),
  remo-08 fica sem PM ligado (sem PM) e remo-09 não manda nada (sem sinal).
"""

import argparse
import json
import math
import random
import socket
import time


def watts_do_ritmo(ritmo_s):
    return 2.8 / (ritmo_s / 500.0) ** 3


class Remo:
    def __init__(self, n):
        self.n = n
        self.nome = "remo-%02d" % n
        self.ip = "192.168.0.%d" % (100 + n)
        self.base = random.uniform(106, 130)  # ritmo /500m em segundos
        self.dist = 0.0
        self.tempo = 0.0
        self.remadas = 0
        self.ritmo = 0.0
        self.voga = 0

    def passo(self, t):
        """Avança 1 s e devolve o pacote JSON (ou None se a placa está 'desligada')."""
        if self.n == 9:
            return None  # sem sinal
        pacote = {"name": self.nome, "ip": self.ip}
        if self.n == 8:
            pacote["source"] = "none"
            return pacote
        pronto = self.n == 6 and t < 15
        parado = self.n == 4 and (t % 40) >= 28
        remando = not pronto and not parado
        if remando:
            self.ritmo = self.base + 4 * math.sin((t + self.n * 7) / 9.0) + random.uniform(-1.5, 1.5)
            self.voga = int(round(24 + (125 - self.ritmo) / 4 + random.random() * 2))
            self.dist += 500.0 / self.ritmo
            self.tempo += 1
            self.remadas += 1 if random.random() < self.voga / 60.0 else 0
        elif parado:
            self.tempo += 1
            self.ritmo, self.voga = 0.0, 0
        watts = int(round(watts_do_ritmo(self.ritmo))) if self.ritmo else 0
        fonte = "usb" if self.n % 2 else "ble"
        pacote.update({
            "state": "connected",
            "device": {"model": "PM5", "serial": "4300%05d" % self.n, "machine": "RowErg",
                       "connection": "USB" if fonte == "usb" else "Bluetooth"},
            "connected_s": int(t),
            "data_age_ms": random.randint(50, 400),
            "live": {
                "elapsed_s": round(self.tempo, 2),
                "distance_m": round(self.dist, 1),
                "workout_type": "Remo livre",
                "workout_state": "Aguardando início" if pronto else "Remando",
                "workout_state_id": 0 if pronto else 1,
                "rowing": remando,
                "stroke_state": 2 if remando else 0,
                "spm": self.voga,
                "pace_s": round(self.ritmo, 2),
                "speed_ms": round(500.0 / self.ritmo, 3) if self.ritmo else 0,
                "power_w": watts,
                "calories": int(self.dist / 15),
                "stroke_count": self.remadas,
                "drag_factor": 120,
                "interval_count": 0,
            },
            "source": fonte,
        })
        if remando:
            pacote["live"]["heart_rate"] = random.randint(140, 170)
        return pacote


def simular(destino, quantos=10, segundos=0):
    """Manda os pacotes de `quantos` remos para destino=(ip, porta), uma vez por segundo."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    remos = [Remo(n) for n in range(1, quantos + 1)]
    inicio = time.monotonic()
    t = 0
    while not segundos or t < segundos:
        for r in remos:
            pacote = r.passo(t)
            if pacote is not None:
                sock.sendto(json.dumps(pacote, ensure_ascii=False).encode("utf-8"), destino)
        t += 1
        time.sleep(max(0.0, inicio + t - time.monotonic()))


def main():
    p = argparse.ArgumentParser(description="Simulador de PMxMonitor para testar o PMxPanel")
    p.add_argument("--destino", default="127.0.0.1:5050", help="ip:porta do PMxPanel (padrão 127.0.0.1:5050)")
    p.add_argument("--remos", type=int, default=10, help="quantos remos simular (padrão 10)")
    p.add_argument("--segundos", type=float, default=0, help="para depois de N segundos (padrão: não para)")
    a = p.parse_args()

    host, _, porta = a.destino.partition(":")
    destino = (host, int(porta or 5050))
    print("simulando %d remos para %s:%d (Ctrl+C para sair)" % (a.remos, destino[0], destino[1]))
    try:
        simular(destino, a.remos, a.segundos)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
