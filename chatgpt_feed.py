"""Catálogo de Kosmos Cosmética para ChatGPT.

Lee los productos publicados de Tiendanube y arma el archivo con el formato de
OpenAI (https://developers.openai.com/commerce/specs/feed): una fila por
variante con precio, stock, imagen y link a la ficha. El workflow lo publica
todos los días en https://kosmos-cosmetica.github.io/kosmos-feed/chatgpt_productos.csv, que es
el link cargado en ChatGPT Business Hub → Productos → «Usar una URL alojada».

Solo datos públicos de la vidriera. Las credenciales llegan por variables de
entorno (secrets del repo): TN_STORE_ID, TN_ACCESS_TOKEN, TN_USER_AGENT.
"""
import csv, html, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

SALIDA = Path(__file__).resolve().parent / "publicar_feed"
ARCHIVO = "chatgpt_productos.csv"
MARCA = "Kosmos Cosmética"
CATEGORIA = "Health & Beauty > Personal Care > Cosmetics > Skin Care"
MONEDA = "ARS"
API = "https://api.tiendanube.com/2025-03"
POR_PAGINA = 200
CAMPOS = ["item_id", "title", "description", "url", "brand", "seller_name",
          "image_url", "additional_image_urls", "availability", "price",
          "sale_price", "condition", "product_category", "is_eligible_search",
          "target_countries", "store_country", "group_id", "listing_has_variations",
          "variant_dict"]

# Qué NO va a ChatGPT (16/12/2026, decisión de Federico): el catálogo es para
# traer clientas nuevas de skincare, así que quedan afuera
#   - las suscripciones del Club (categoría «SUSCRIPCIONES…» o «suscripción» en el nombre),
#   - los accesorios y el merch (categoría ACCESORIOS) que no son además un
#     producto o kit de skincare: neceser, gorra, funda, colita, espejo, vincha, pad…
#     Los kits que traen un accesorio (parches, espejo) siguen porque también
#     están en una categoría de skincare (OJOS, KITS, SERUMS, etc.),
#   - las variantes sin stock: cuando vuelve el stock, vuelven solas al día siguiente.
# Las preventas siguen mientras se puedan comprar.
CAT_SUSCRIPCIONES = {39332209}
CAT_ACCESORIOS = 15070488
CAT_SKINCARE = {
    14827964, 15070484, 40091953, 15070485, 15070486, 33645829, 40581381,  # limpiadores, exfoliantes, tónicos, serums, hidratantes, ojos, cejas
    28436225, 26769802, 37582511,                                          # autobronceante, aceites, refills
    39332205, 25637321, 15070487, 26177930, 22519111,                      # kits, primeros pasos, sets, packs, rutinas a medida
    15027821, 15027822, 15027823, 15027824, 15027984, 15070466,            # preocupación y subcategorías
}
# Accesorios que SÍ queremos mostrar aunque estén solo en ACCESORIOS
# (lanzamientos de enero-febrero 2027). Se buscan por nombre.
ACCESORIOS_SI = re.compile(r"travel\s*set|puffy", re.I)


def _get(path, **params):
    e = {k: os.environ.get(k, "").strip() for k in ("TN_STORE_ID", "TN_ACCESS_TOKEN", "TN_USER_AGENT")}
    if not all(e.values()):
        raise SystemExit("Faltan TN_STORE_ID, TN_ACCESS_TOKEN o TN_USER_AGENT")
    url = "%s/%s%s?%s" % (API, e["TN_STORE_ID"], path, urllib.parse.urlencode(params))
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + e["TN_ACCESS_TOKEN"],
                                               "User-Agent": e["TN_USER_AGENT"]})
    for intento in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return [] if r.status == 204 else json.load(r)
        except urllib.error.HTTPError as ex:
            if ex.code == 404 and "Last page" in ex.read().decode("utf-8", "replace"):
                return []
            if ex.code not in (429, 500, 502, 503, 504) or intento == 3:
                raise SystemExit("Tiendanube respondió HTTP %s en %s" % (ex.code, path))
        except (TimeoutError, ConnectionError, urllib.error.URLError):
            if intento == 3:
                raise
        time.sleep(5 * 3 ** intento)


def _num(v):
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n or None


def texto(v):
    """Tiendanube devuelve los textos por idioma ({"es": ...})."""
    if isinstance(v, dict):
        v = v.get("es") or next(iter(v.values()), "")
    return v or ""


def prolijo(t):
    """La descripción es el texto del anuncio en ChatGPT Ads (26/11/2026): las
    líneas de encabezado vienen en mayúsculas («GEL DE LIMPIEZA FACIAL»), los
    activos partidos en dos líneas («… · + Té Verde») y el tamaño entre guiones
    («- 200 ml -»). Se emprolija sin tocar el contenido."""
    partes = []
    for seg in [x.strip() for x in t.split(" · ") if x.strip()]:
        seg = re.sub(r"^-\s*(.*?)\s*-$", r"\1", seg)          # «- 200 ml -» → «200 ml»
        seg = re.sub(r"\s+([,.;:])", r"\1", seg)               # «Toner , formulado» → «Toner, formulado»
        letras = [c for c in seg if c.isalpha()]
        if letras and sum(c.isupper() for c in letras) / len(letras) > 0.6:
            # Si el mismo texto aparece más adelante bien escrito («Brightening
            # Drops»), se usa ese; si no, minúsculas con siglas respetadas.
            m = re.search(re.escape(seg), t[len(seg):], flags=re.I)
            otro = m.group(0) if m else ""
            seg = otro if (otro and not otro.isupper()) else suave(seg)
        if seg.startswith("+") and partes:
            partes[-1] = partes[-1] + " " + seg                  # activos partidos en dos líneas
        else:
            partes.append(seg)
    return " · ".join(partes)


def limpio(h, tope=4500):
    t = re.sub(r"<(br|/p|/li|/h\d)\s*/?>", "\n", texto(h), flags=re.I)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    t = re.sub(r"[ \t ]+", " ", t)
    # Una sola línea por producto: algunos lectores de CSV se traban con saltos
    # de línea dentro de un campo, aunque vayan entre comillas.
    t = re.sub(r"\s*\n\s*", " · ", t).strip(" ·")
    t = prolijo(t)
    return t[:tope].rsplit(" ", 1)[0] + "…" if len(t) > tope else t


SIGLAS = {"AHA", "BHA", "PHA", "SPF", "FPS", "UV", "UVA", "UVB", "ML", "GR", "DIY", "LED", "PH", "B5", "B3", "Q10", "HA"}


PROPIOS = {"KOSMOS": "Kosmos", "VITC": "VitC"}


def suave(t):
    """Los nombres de Tienda Nube arrancan en mayúsculas («GEL DE LIMPIEZA - …»).
    Pasa a minúsculas sólo las palabras en mayúsculas sostenidas y respeta siglas,
    letras sueltas (vitamina C) y números; la primera letra queda en mayúscula."""
    def palabra(m):
        w = m.group(0)
        if w.upper() in PROPIOS:
            return PROPIOS[w.upper()]
        if w in ("Y", "O", "E", "A", "U"):
            return w.lower()  # conjunciones y preposiciones sueltas
        if len(w) <= 1 or w.upper() in SIGLAS or any(c.isdigit() for c in w):
            return w
        return w.lower()
    t = re.sub(r"\b[A-ZÁÉÍÓÚÑÜ][A-ZÁÉÍÓÚÑÜ0-9]*\b", lambda m: palabra(m) if (len(m.group(0)) > 1 or m.group(0) in "YOEAU") else m.group(0), t)
    return t[:1].upper() + t[1:]


def titular(nombre, valores, tope=150):
    """Nombre + variante sin pasar el tope y sin cortar la variante: si no entra,
    se acorta el nombre (antes se cortaba al final y 23 variantes quedaban iguales)."""
    cola = (" - " + " / ".join(valores)) if valores else ""
    base = suave(nombre)
    if len(base) + len(cola) > tope:
        base = base[:max(20, tope - len(cola) - 1)].rsplit(" ", 1)[0].rstrip(" -/+") + "…"
    return (base + cola)[:tope]


def monto(n):
    return "%.2f %s" % (n, MONEDA)


def productos():
    pagina, out = 1, []
    while True:
        lote = _get("/products", per_page=POR_PAGINA, page=pagina,
                       fields="id,name,description,handle,canonical_url,published,attributes,"
                              "variants,images,free_shipping,categories")
        if not lote:
            break
        out += lote
        if len(lote) < POR_PAGINA:
            break
        pagina += 1
    return out


def motivo_fuera(p, nombre):
    """Devuelve por qué un producto no va a ChatGPT, o "" si va."""
    cats = {c.get("id") if isinstance(c, dict) else c for c in (p.get("categories") or [])}
    if cats & CAT_SUSCRIPCIONES or re.search(r"suscrip", nombre + " " + texto(p.get("handle")), re.I):
        return "suscripción"
    if CAT_ACCESORIOS in cats and not (cats & CAT_SKINCARE) and not ACCESORIOS_SI.search(nombre):
        return "accesorio/merch"
    return ""


FUERA = {}  # producto → motivo, para el resumen


def filas(prods):
    for p in prods:
        if not p.get("published"):
            continue
        nombre = texto(p.get("name")).strip()
        motivo = motivo_fuera(p, nombre)
        if motivo:
            FUERA[nombre] = motivo
            continue
        url = p.get("canonical_url") or "https://www.kosmoscosmetica.com/productos/%s/" % texto(p.get("handle"))
        imagenes = {i.get("id"): i.get("src") for i in (p.get("images") or []) if i.get("src")}
        orden = [i.get("src") for i in sorted(p.get("images") or [], key=lambda i: i.get("position") or 0) if i.get("src")]
        desc = limpio(p.get("description")) or nombre
        variantes = p.get("variants") or []
        varias = len(variantes) > 1
        atributos = [texto(a).strip().rstrip(":").strip() for a in (p.get("attributes") or [])]
        for v in variantes:
            lista = _num(v.get("price"))
            if not lista:
                continue  # sin precio o regalo: no va a ChatGPT
            promo = _num(v.get("promotional_price"))
            valores = [texto(x) for x in (v.get("values") or []) if texto(x)]
            titulo = titular(nombre, valores if varias else [])
            img = imagenes.get(v.get("image_id")) or (orden[0] if orden else "")
            if not img:
                continue  # OpenAI exige imagen
            extra = [u.replace(",", "%2C") for u in orden if u != img][:9]
            maneja_stock = v.get("stock_management")
            stock = v.get("stock")
            if maneja_stock and stock is not None and stock <= 0:
                FUERA.setdefault("(variantes sin stock)", 0)
                FUERA["(variantes sin stock)"] += 1
                continue  # sin stock no va; vuelve sola cuando hay stock
            disponible = "in_stock"
            yield {
                "item_id": str(v.get("id")),
                "title": titulo,
                "description": desc,
                "url": url + ("?variant=%s" % v.get("id") if varias else ""),
                "brand": MARCA,
                "seller_name": MARCA,
                "image_url": img,
                "additional_image_urls": ",".join(extra),
                "availability": disponible,
                "price": monto(lista),
                "sale_price": monto(promo) if (promo and promo < lista) else "",
                "condition": "new",
                "product_category": CATEGORIA,
                "is_eligible_search": "true",
                # Obligatorios según la especificación de OpenAI (16/11/2026).
                "target_countries": "AR",
                "store_country": "AR",
                # Variantes agrupadas bajo el producto (spec de OpenAI: group_id,
                # listing_has_variations y variant_dict serializado como JSON).
                "group_id": str(p.get("id")) if varias else "",
                "listing_has_variations": "true" if varias else "",
                "variant_dict": json.dumps(dict(zip(atributos or ["Opción"] * len(valores), valores)),
                                           ensure_ascii=False) if (varias and valores and len(atributos) >= len(valores)) else "",
            }


def main():
    rs = list(filas(productos()))
    if len(rs) < 20:
        # Si Tiendanube devolvió casi nada, mejor no pisar el archivo bueno.
        raise SystemExit("Solo %d productos: algo anda mal, no publico." % len(rs))
    SALIDA.mkdir(exist_ok=True)
    with open(SALIDA / ARCHIVO, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CAMPOS)
        w.writeheader()
        w.writerows(rs)
    # Página mínima para que la raíz del sitio no dé 404.
    (SALIDA / "index.html").write_text(
        '<!doctype html><meta charset="utf-8"><title>Kosmos Cosmética</title>'
        '<p>Catálogo para ChatGPT: <a href="%s">%s</a></p>' % (ARCHIVO, ARCHIVO), encoding="utf-8")
    # Que Google y otros buscadores no lo indexen. No bloquea a ChatGPT:
    # es un encabezado de respuesta, no un robots.txt que impida bajarlo.
    (SALIDA / "_headers").write_text("/*\n  X-Robots-Tag: noindex, nofollow\n", encoding="utf-8")
    promo = sum(bool(r["sale_price"]) for r in rs)
    sin_stock = FUERA.pop("(variantes sin stock)", 0)
    print("Feed: %d variantes (%d con precio promocional) → %s" % (len(rs), promo, SALIDA / ARCHIVO))
    print("Afuera: %d variantes sin stock; %d suscripciones; %d accesorios/merch"
          % (sin_stock, sum(m == "suscripción" for m in FUERA.values()),
             sum(m == "accesorio/merch" for m in FUERA.values())))
    if "--resumen" in sys.argv:
        for n, m in sorted(FUERA.items(), key=lambda x: (x[1], x[0])):
            print("  fuera (%s): %s" % (m, n))
    if "--resumen" in sys.argv:
        for r in rs[:5]:
            print(" | ".join([r["item_id"], r["title"], r["price"], r["sale_price"], r["availability"], r["url"]]))


if __name__ == "__main__":
    main()
