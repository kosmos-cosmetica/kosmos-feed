"""Excluye de la campaña de catálogo de ChatGPT Ads los productos agotados.

Por qué existe (2/12/2026): OpenAI no actualiza el stock de los productos que ya
tiene cargados (la carga diaria por SFTP queda «completed» pero el índice sigue
mostrando como disponibles productos agotados, y la API de cambios devuelve 503).
Para no pagar clics a productos que no se pueden comprar, el grupo de anuncios
excluye por item_id todo lo que OpenAI tiene cargado y hoy no está en el CSV.
Desde el 16/12/2026 el CSV ya no trae agotados, suscripciones ni accesorios/merch
(ver chatgpt_feed.py), así que todo eso queda excluido de la campaña por esta vía.

Lee el CSV que arma chatgpt_feed.py y reescribe el filtro completo del grupo.
Necesita OPENAI_ADS_API_KEY. Solo toca el filtro de productos del grupo: no
cambia presupuesto, estado ni nada más de la campaña.
"""
import csv
import json
import os
import sys
import urllib.error
import urllib.request
import uuid

API = "https://api.ads.openai.com/v1"
UA = "kosmos-feed/1.0 (+https://kosmoscosmetica.com)"
FEED = "fd_87ed1b9d9671dd929b069cc34afd4a30"
GRUPO = "adgrp_d3f43e0fc8c481919a46c4803ce3dffc"
CSV = "publicar_feed/chatgpt_productos.csv"
MAX_VALORES = 100      # OpenAI acepta hasta 100 valores por condición
MINIMO = 50            # si quedarían menos productos, algo anda mal: no se toca nada
BASE = [{"field": "title", "operator": "not_contains", "values": ["suscripción"]}]


def pedir(metodo, path, cuerpo=None):
    req = urllib.request.Request(
        API + path, method=metodo,
        data=json.dumps(cuerpo).encode() if cuerpo is not None else None,
        headers={"Authorization": "Bearer " + os.environ["OPENAI_ADS_API_KEY"],
                 "User-Agent": UA, "Content-Type": "application/json",
                 "Idempotency-Key": str(uuid.uuid4())})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode() or "{}")


def consultar(filtros):
    items, despues = [], None
    while True:
        cuerpo = {"filters": filtros, "limit": 100}
        if despues:
            cuerpo["after"] = despues
        d = pedir("POST", "/feeds/%s/products/query" % FEED, cuerpo)
        items += d.get("data") or []
        if not d.get("has_more"):
            return items
        despues = d.get("last_id")


def main():
    filas = list(csv.DictReader(open(CSV, encoding="utf-8")))
    if len(filas) < 20:
        sys.exit("El CSV tiene %d filas: no se toca la campaña." % len(filas))
    web = {r["item_id"]: r for r in filas}
    indexados = {str(x["item_id"]) for x in consultar([])}
    excluir = sorted({i for i, r in web.items() if r["availability"] == "out_of_stock"}
                     | (indexados - set(web)))
    filtros = BASE + [{"field": "item_id", "operator": "not_in",
                       "values": excluir[i:i + MAX_VALORES]}
                      for i in range(0, len(excluir), MAX_VALORES)]
    quedan = consultar(filtros)
    if len(quedan) < MINIMO:
        sys.exit("Quedarían %d productos (mínimo %d): no se toca la campaña."
                 % (len(quedan), MINIMO))
    pedir("POST", "/ad_groups/%s" % GRUPO,
          {"product_set": {"product_feed_id": FEED, "filters": filtros}})
    print("ChatGPT Ads: %d productos en la campaña, %d excluidos (fuera del catálogo de hoy)."
          % (len(quedan), len(excluir)))


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as e:
        sys.exit("OpenAI contestó %s: %s" % (e.code, e.read().decode()[:300]))
