# PMxPanel

Painel ao vivo dos remos Concept2 que usam o [PMxMonitor](https://github.com/tiagoferreto/pmxmonitor). Roda num computador da rede e mostra os 10 remos numa TV.

```
PMxMonitor (ESP32 + PM4/PM5)  --UDP 5050, JSON 1x/s-->  PMxPanel (computador)  --navegador-->  TV
                                                              |
                                                         pmxpanel.db (SQLite)
```

- Recebe os dados de até 10 PMxMonitor por UDP, identificando cada um pelo nome do remo.
- Mostra o painel no layout Compacta (grade 2×5: distância, ritmo /500m e voga), atualizado a cada segundo.
- Guarda cada leitura num banco SQLite, que pode ser exportado como planilha.

O servidor (`pmxpanel.py`) é um programa em Python que só usa a biblioteca padrão: não há nada para instalar além do próprio Python.

Há também uma versão que desenha o painel direto na tela, sem navegador, com Pygame: veja [Painel na tela, sem navegador](#painel-na-tela-sem-navegador).

## Instalar

1. Instale o Python 3.8 ou mais novo: <https://www.python.org/downloads/> (no Windows, marque "Add Python to PATH").
2. Baixe este repositório (botão **Code › Download ZIP** no GitHub, ou `git clone`).

## Rodar

```
python3 pmxpanel.py
```

No Windows, use `python pmxpanel.py`. Ao abrir, o programa mostra o IP deste computador e o endereço do painel:

```
PMxPanel 0.1.0
  banco de dados: C:\pmxpanel\pmxpanel.db
  IP para a configuração dos PMxMonitor: 192.168.0.10
  painel: http://localhost:8080
          http://192.168.0.10:8080
```

1. Em cada PMxMonitor, na aba **Rede**, coloque o nome do remo (`remo-01` a `remo-10`) e o IP mostrado acima.
2. Abra o painel no navegador da TV ou do computador ligado à TV. Aperte **F** (ou dê dois cliques) para tela cheia.

Para a TV abrir o painel sozinha, dá para iniciar o Chrome em modo quiosque: `chrome --kiosk http://localhost:8080`.

Se os remos não aparecerem, verifique se o firewall do computador libera a porta UDP 5050 (no Windows, aceite o aviso do firewall na primeira vez que o programa abrir, marcando a rede privada).

### Opções

| Opção | Padrão | Para quê |
|---|---|---|
| `--porta-udp` | 5050 | porta onde os PMxMonitor enviam os dados |
| `--porta-web` | 8080 | porta do painel no navegador |
| `--banco` | `pmxpanel.db` | arquivo do banco de dados |
| `--sem-banco` | | não guarda as leituras |
| `--remos` | | ordem fixa da grade, por exemplo `--remos remo-01,remo-02,remo-03` |
| `--sem-sinal` | 5 | segundos sem dados até o remo aparecer como "sem sinal" |

## Painel na tela, sem navegador

O `painel_tv.py` mostra o mesmo layout numa janela própria, desenhada com Pygame. Ele recebe os dados e grava no mesmo banco, então roda **no lugar** do `pmxpanel.py`, e não junto: os dois usam a porta UDP 5050. Foi feito para testar num computador comum e depois ir para um Raspberry Pi Zero ligado na TV.

Instalar, uma vez só, dentro da pasta do repositório:

```
python3 -m venv .venv
.venv/bin/python -m pip install pygame-ce
```

`pygame-ce` é a edição da comunidade do Pygame, que já vem pronta para as versões mais novas do Python. O `pygame` original também serve.

Testar com 10 remos simulados (não grava nada no banco):

```
.venv/bin/python painel_tv.py --simular
```

Usar com as placas:

```
.venv/bin/python painel_tv.py
```

No Windows, crie com `python -m venv .venv` e troque `.venv/bin/python` por `.venv\Scripts\python`.

Enquanto nenhum remo aparece, o topo mostra o IP e a porta para colocar na aba **Rede** de cada PMxMonitor. Se o firewall perguntar, permita que o Python receba conexões.

| Tecla | O que faz |
|---|---|
| F | entra e sai da tela cheia |
| Esc | sai da tela cheia |
| Q | fecha |

Valem também as opções `--porta-udp`, `--banco`, `--sem-banco`, `--remos` e `--sem-sinal`, iguais às de cima, e `--tela-cheia`, que já abre ocupando a tela toda.

Para exportar a planilha com este painel aberto, rode também `python3 pmxpanel.py --porta-udp 5051` e use os endereços de [Banco de dados](#banco-de-dados).

No Raspberry Pi (ainda não testado): `sudo apt install python3-pygame` e `python3 painel_tv.py --tela-cheia`.

A fonte é a Barlow Condensed, incluída em `fontes/` com a licença dela (SIL Open Font License).

## Em que posição cada remo aparece

Sem `--remos`, um nome que termina com um número de 1 a 10 vai para essa posição (`remo-03` fica na 3ª). Os outros nomes ocupam a primeira posição livre, na ordem em que chegam. A posição de cada nome fica guardada no banco, então continua a mesma quando o programa reinicia. Para recomeçar do zero, apague a tabela `remos` ou o arquivo do banco.

## Estados de cada remo no painel

| No painel | Quando |
|---|---|
| remando (verde) | o PM está registrando remadas |
| parado (laranja) | treino em andamento, sem remar agora |
| pronto (azul) | PM aguardando o início do treino |
| concluído (roxo) | treino concluído ou encerrado no PM |
| PM desligado | a placa está na rede, mas sem PM4/PM5 conectado |
| conectando ao PM | o PM está conectando e ainda não mandou dados |
| sem sinal | nenhum dado da placa há mais de 5 segundos |

A classificação (1º, 2º...) é por distância, entre quem tem treino em andamento. O líder fica com a borda amarela.

## Banco de dados

As leituras ficam no arquivo `pmxpanel.db` (SQLite), na tabela `leituras`: uma linha por segundo para cada remo com PM conectado, com hora, nome do remo, tempo, distância, ritmo, voga, potência, frequência cardíaca, calorias, remadas e o JSON completo recebido. Pacotes sem dados do PM (placa ligada sem PM) não são guardados.

Para baixar como planilha (CSV com `;`, abre no Excel):

- tudo: <http://localhost:8080/api/leituras.csv>
- um remo: <http://localhost:8080/api/leituras.csv?remo=remo-03>
- um período: `?desde=2026-12-13T08:00&ate=2026-12-13T12:00`

O arquivo também abre em qualquer programa de SQLite, como o [DB Browser for SQLite](https://sqlitebrowser.org/).

## Testar sem as placas

O simulador manda pacotes falsos no mesmo formato dos PMxMonitor:

```
python3 simulador.py
```

Ele simula 10 remos: o `remo-04` para de vez em quando, o `remo-06` só começa depois de 15 segundos, o `remo-08` fica sem PM e o `remo-09` não manda nada. Para mandar a outro computador: `python3 simulador.py --destino 192.168.0.10:5050`.

Testes automáticos: `python3 -m unittest discover tests`.

## Formato dos dados recebidos

Cada PMxMonitor manda um datagrama UDP com JSON a cada segundo (ver `src/panel_push.cpp` no PMxMonitor):

```json
{
  "name": "remo-03", "ip": "192.168.0.103", "source": "usb",
  "state": "connected", "device": {"model": "PM5", "connection": "USB"},
  "live": {"elapsed_s": 312.4, "distance_m": 1240.5, "pace_s": 112.3, "spm": 28,
           "power_w": 231, "rowing": true, "workout_state_id": 1, "workout_state": "Remando"}
}
```

`source` é `usb`, `ble` ou `none` (sem PM). Sem dados do PM, não vem o `live`.

## Endereços do servidor

| Endereço | O que é |
|---|---|
| `/` | o painel |
| `/eventos` | atualização ao vivo (Server-Sent Events) |
| `/api/estado` | estado atual dos 10 remos em JSON |
| `/api/leituras.csv` | leituras guardadas, em CSV |
