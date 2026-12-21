"""Crea PRODUCTOS.qvd, un QVD de ejemplo con datos inventados. Uso: python crear_ejemplo.py DESTINO.qvd"""
import datetime as dt
import random
import struct
import sys
from pathlib import Path

random.seed(7)
N = 1200
ADJ = ["clásico", "liviano", "reforzado", "compacto", "premium", "económico", "artesanal", "doble", "mini", "familiar"]
COSAS = ["Mate de calabaza", "Termo de acero", "Yerba suave", "Bombilla de alpaca", "Alfajor de maicena",
         "Dulce de leche", "Taza de cerámica", "Mochila urbana", "Cuaderno rayado", "Lámpara de escritorio",
         "Silla plegable", "Mantel de algodón", "Cafetera italiana", "Set de cubiertos", "Paraguas negro",
         "Linterna recargable", "Jarra de vidrio", "Bolso de mano", "Botella reutilizable", "Agenda anual"]
COLORES = ["rojo", "azul", "verde", "negro", "blanco", "gris", "natural", "marrón"]
descripciones = sorted({f"{c} {a} {col}" for c in COSAS for a in ADJ for col in COLORES})
random.shuffle(descripciones)
descripciones = descripciones[:640]
inicio = dt.datetime(2019, 1, 1)
fechas = sorted({inicio + dt.timedelta(days=random.randrange(2500), seconds=random.randrange(86400)) for _ in range(313)})

filas = []
for i in range(N):
    filas.append({
        "COD_PRODUCTO": 10001 + i,
        "DESCRIPCION": random.choice(descripciones),
        "FECHA_ALTA": random.choice(fechas),
        "VIGENTE": random.choice("SSSSN"),
        "COD_CATEGORIA": random.randrange(1, 169),
        "PRECIO": round(random.uniform(500, 90000), 2),
        "COD_DEPOSITO": random.randrange(1, 6),
    })

def serial(d):  # días desde 30/12/1899, como Qlik
    return (d - dt.datetime(1899, 12, 30)).total_seconds() / 86400

def simbolo(campo, v):
    if campo == "FECHA_ALTA":
        return b"\x06" + struct.pack("<d", serial(v)) + v.strftime("%d/%m/%Y %H:%M:%S").encode() + b"\x00"
    if campo == "PRECIO":
        return b"\x02" + struct.pack("<d", v)
    if isinstance(v, int):
        return b"\x01" + struct.pack("<i", v)
    return b"\x04" + v.encode("utf-8") + b"\x00"

FORMATO = {"COD_PRODUCTO": ("FIX", 0), "DESCRIPCION": ("UNKNOWN", 0), "FECHA_ALTA": ("TIMESTAMP", 0),
           "VIGENTE": ("UNKNOWN", 0), "COD_CATEGORIA": ("FIX", 0), "PRECIO": ("REAL", 2), "COD_DEPOSITO": ("FIX", 0)}
campos = list(FORMATO)
simbolos, indices, anchos = {}, {}, {}
for c in campos:
    vals = list(dict.fromkeys(f[c] for f in filas))
    simbolos[c] = vals
    indices[c] = {v: k for k, v in enumerate(vals)}
    anchos[c] = max(1, (len(vals) - 1).bit_length())
bit, offs = 0, {}
for c in campos:
    offs[c] = bit
    bit += anchos[c]
rec_size = (bit + 7) // 8
tablas, pos, meta = b"", 0, {}
for c in campos:
    t = b"".join(simbolo(c, v) for v in simbolos[c])
    meta[c] = (pos, len(t))
    tablas += t
    pos += len(t)
registros = bytearray()
for f in filas:
    n = 0
    for c in campos:
        n |= indices[c][f[c]] << offs[c]
    registros += n.to_bytes(rec_size, "little")

xml = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>', "<QvdTableHeader>",
       "  <QvBuildNo>50689</QvBuildNo>", "  <TableName>PRODUCTOS</TableName>", "  <Fields>"]
for c in campos:
    tipo, dec = FORMATO[c]
    xml += ["    <QvdFieldHeader>", f"      <FieldName>{c}</FieldName>", f"      <BitOffset>{offs[c]}</BitOffset>",
            f"      <BitWidth>{anchos[c]}</BitWidth>", "      <Bias>0</Bias>",
            f"      <NumberFormat><Type>{tipo}</Type><nDec>{dec}</nDec><UseThou>0</UseThou></NumberFormat>",
            f"      <NoOfSymbols>{len(simbolos[c])}</NoOfSymbols>", f"      <Offset>{meta[c][0]}</Offset>",
            f"      <Length>{meta[c][1]}</Length>", "    </QvdFieldHeader>"]
xml += ["  </Fields>", "  <Compression></Compression>", f"  <RecordByteSize>{rec_size}</RecordByteSize>",
        f"  <NoOfRecords>{N}</NoOfRecords>", f"  <Offset>{len(tablas)}</Offset>",
        f"  <Length>{len(registros)}</Length>", "</QvdTableHeader>", ""]
Path(sys.argv[1]).write_bytes("\r\n".join(xml).encode("utf-8") + b"\x00" + tablas + bytes(registros))
if len(sys.argv) > 2:  # control: valores esperados en CSV
    import csv
    with open(sys.argv[2], "w", newline="", encoding="utf-8") as fp:
        w = csv.writer(fp)
        w.writerow(campos)
        for f in filas:
            w.writerow([f[c].isoformat(sep=" ") if c == "FECHA_ALTA" else f[c] for c in campos])
