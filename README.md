# ConversorQVD

**Versión 1.10.1** · [Cambios](CHANGELOG.md) · [Guía de uso](#guía-de-uso)

Conversor directo de archivos **QlikView (`.qvd`)** a **Apache Parquet (`.parquet`)** o **CSV (`.csv` / `.zip` / `.csv.gz` / `.csv.zst`)** o **Excel (`.xlsx`)** en Python, sin necesidad de instalar QlikView.

Está pensado para procesar archivos QVD grandes (de varios GB) con memoria acotada, respetando los tipos de datos reales almacenados en el archivo binario, verificando la integridad de la salida e informando recomendaciones sobre los campos.

## Guía de uso

[`Guia_de_uso_ConversorQVD.html`](Guia_de_uso_ConversorQVD.html) explica paso a paso, con capturas, cómo usar la aplicación de escritorio. Está pensada para personas sin conocimientos técnicos: incluye preguntas frecuentes, atajos de teclado y el historial de versiones. Es un único archivo, con las imágenes incluidas, que se abre con doble clic en cualquier navegador. Viaja siempre junto a `ConversorQVD.exe`, en la carpeta del portable y en el ZIP de cada versión, y se abre también desde la ayuda de la aplicación (**F1** → **Abrir guía completa**).

Para regenerarla después de cambiar la interfaz, ejecutá `python guia/regenerar_guia.py`: crea un QVD con datos inventados (`PRODUCTOS.qvd`), recorre la aplicación sacando las capturas y arma el HTML. Revisá las capturas antes de publicarla.

Desde GitHub, entrá al archivo, usá el botón **Download raw file** y abrí el archivo descargado: la página del repositorio muestra el código HTML, no la guía.

---

## Características principales

- **Aplicación portable de Windows (`ConversorQVD.exe`):** interfaz de escritorio moderna sin instalación; permite elegir archivos/carpetas (o arrastrarlos), elegir limpiezas por campo, elegir salida Parquet, Excel o CSV (con separador, comillas y compresión; avisa si el separador elegido aparece dentro de los textos y sugiere otro), seguir el progreso en tiempo real y consultar la tabla de campos (con menú **Ayuda**). Tiene seis secciones: **Archivos**, **Explorar**, **Preparar salida**, **Consultar**, **Convertir** y **Resultados**. Al abrirse, consulta el número de la última versión y avisa en la cabecera si hay una nueva (se desactiva desde **Ayuda**). **Ayuda → Buscar actualizaciones…** consulta los releases de GitHub y, si la persona acepta, descarga la versión nueva, comprueba su SHA-256 y reemplaza los archivos del programa, sin tocar los demás. La versión anterior queda al lado, en una carpeta terminada en `.anterior`, hasta la próxima actualización.
- **Salida Parquet, CSV o Excel en streaming:**
  - **Parquet (`--format parquet`):** compresión `zstd`, `snappy`, `gzip` o sin compresión, respetando `int32`, `float64`, `date32`, `timestamp[us]` y `string`.
  - **CSV (`--format csv`):** permite elegir delimitador (`;`, `,`, `TAB`, `|` o personalizado), encierra texto entre comillas dobles RFC-4180 para que los saltos de línea o separadores dentro de un texto **no rompan filas ni columnas**, agrega la marca UTF-8 (BOM) para que Excel muestre bien tildes y eñes al abrirlo con doble clic, y soporta compresión directa a `.zip` (compatible con archivos > 4 GB vía Zip64), `.csv.gz` o `.csv.zst`.
  - **Excel (`--format xlsx`):** un libro por archivo, con números, fechas y textos como tales, títulos fijos y filtro. Hasta 1.048.575 filas: lo que no entra se rechaza antes de escribir. Los números de más de 15 cifras y las fechas anteriores a marzo de 1900 van como texto, con aviso, para no cambiarlos.
- **Tipos fieles a los datos reales (sin pérdida silenciosa):** inspecciona las tablas de símbolos binarias además del XML para evitar pérdidas cuando el XML dice `FIX` pero los datos son texto o mixtos.
- **Limpieza opcional y optimizada de HTML (`--clean-html`):** permite elegir columnas globales (`DETALLE`), por archivo (`NOTAS:DETALLE`) o autodetectar (`auto`) para agregar `<COL>_LIMPIO` sin HTML ni entidades, preservando saltos de párrafo (`\n` / `\n\n`) y acelerando textos repetidos con caché por símbolo.
- **Otras limpiezas (`--clean`), para textos, números y fechas:** quitar espacios, caracteres invisibles o tildes, dejar vacío lo que significa «sin dato», dejar solo los dígitos, y convertir a número (`$ 1.234,56`, `USD 1,234.56`, o las dos formas mezcladas en un campo), a fecha, a verdadero o falso o a texto; completar los vacíos con el promedio, la mediana, el más frecuente, el valor de la fila anterior o uno fijo; reemplazar valores con una tabla (`--replace CAMPO=TABLA.csv`); redondear, y vaciar o limitar los atípicos. Lo que se calcula usa todas las filas del archivo, aunque haya un filtro. Se agrega `<COL>_LIMPIO` con su tipo; el original no cambia. Lo que no se puede convertir queda vacío y se informa.
- **Usa los núcleos de cada PC:** comprime el ZIP en varios hilos (con zlib-ng) y limpia el HTML en varios procesos desde 4 núcleos lógicos. En una PC con un solo núcleo funciona igual, aunque tarda más. `--workers` limita cuántos usar.
- **Exportar solo una parte:** elegí campos y filtrá filas con condiciones sobre fechas, números y textos, combinadas con Y, O, NO y paréntesis (`--columns`, `--exclude-columns`, `--filter`, `--filter-combine`). La salida termina en `_filtrado`.
- **Quitar o marcar filas repetidas o con valores atípicos:** repetidas en toda la fila o en los campos elegidos, y queda la primera, la última o la de mayor valor en un campo (`--drop-duplicates`, `--keep`, `--drop-outliers`). Se comparan los valores ya limpios, así que «Ana » y «Ana» son la misma; con `--drop-original`, los originales. También se pueden dejar y marcar con una columna de verdadero o falso, `REPETIDA` o `ATIPICO` (`--mark-duplicates`, `--mark-outliers`). En la aplicación se ven antes de decidir, y las quitadas se pueden guardar aparte.
- **Cambiar campos:** otro nombre en la salida (`--rename`) y, en los campos que guardan número y texto, exportar el texto, el número o los dos (`--dual`).
- **Elegir qué convertir (en la aplicación):** los archivos procesados, el resultado de la última consulta, los originales completos, o varias cosas a la vez. Cada opción dice cuántas filas tiene, y todo queda en **Resultados**. Un archivo sin cambios sale una sola vez aunque se pidan procesados y originales.
- **Base DuckDB (en la aplicación):** todo lo elegido en una sola base, con una tabla por cada elemento. La base anterior se reemplaza solo si nada falló.
- **Consultar sin convertir:** SQL sobre uno o varios QVD (sección **Consultar** o `--query`), con consultas de ejemplo, cruces sugeridos y unión de archivos con los mismos campos. En la aplicación, cada tabla respeta los filtros de filas de **Preparar salida**, salvo que se elija **Originales completos**. El resultado se convierte desde **Convertir** a Parquet, CSV, Excel o una base DuckDB, y **Resultados** muestra la consulta y los filtros aplicados. Las consultas no tienen acceso a otros archivos.
- **Recetas y automatización:** una receta (`.receta.json`) guarda los archivos, los campos, los filtros y las opciones de salida. Se repite desde la ventana o con `--recipe`, también desde una tarea programada. Si a un QVD le falta un campo de la receta, no se convierte y se avisa.
- **Solo lo que cambió y constancia:** `--only-changed` omite los QVD que siguen iguales; `--receipt` deja una constancia por salida, con SHA-256, filas, filtros y nivel de verificación.
- **Reglas de calidad:** qué tiene que cumplir cada campo (no está vacío, no se repite, está entre dos valores, está en una lista, es un CUIT o CUIL válido, tiene cierto largo…), con cuántas filas no cumplen, ejemplos e informe HTML. Distingue errores de avisos, y las reglas se guardan en la receta.
- **Comparar dos versiones de un archivo (en la aplicación):** por una clave de uno o varios campos, dice qué filas son nuevas, cuáles se eliminaron y qué valores cambiaron, antes y después. Avisa si la clave se repite o si un campo cambió de tipo, y exporta todas las diferencias a CSV, Excel o Parquet.
- **Gráficos, comparación e información técnica:** distribución y valores más frecuentes de cada campo, diferencias de estadísticas entre dos archivos, y origen y peso de cada campo del QVD.
- **Estadísticas y vista previa sin convertir:** distintos, nulos, mínimo, mediana, promedio, máximo, largo de los textos y valor más frecuente de cada campo, con exportación a CSV o HTML, y las primeras 100 filas del original o de la salida, con los campos, nombres y filtros elegidos. También estima el tamaño de la salida y avisa si puede no entrar en el disco.
- **Registro de ejecución:** pasos, tiempos, avisos y errores de cada tarea, con avance en vivo; se puede copiar o guardar.
- **Verificación automática contra QVD y resumen de campos:** valida encabezados y una muestra de filas contra los bytes crudos del QVD, o todas las filas y campos con `--verify-full` (en la ventana, **Verificar todas las filas**). El resultado siempre indica qué nivel se usó. También muestra la tabla completa de columnas, nulos y recomendaciones.

---

## Estructura de la carpeta `ConversorQVD`

```text
ConversorQVD/
├── Portable/
│   └── ConversorQVD/
│       ├── ConversorQVD.exe   # App gráfica portable de Windows (sin instalación)
│       ├── ConversorQVD-consola.exe  # Línea de comandos, sin Python
│       ├── Guia_de_uso_ConversorQVD.html  # Guía de uso (va siempre junto al .exe)
│       └── _internal/         # Librerías empaquetadas (copiar junto al .exe)
├── assets/
│   └── conversor_qvd.ico      # Ícono de la aplicación
├── conversor_qvd.py           # Motor principal (CLI, API y modo interactivo)
├── conversor_qvd_gui.py       # Interfaz gráfica moderna (PyQt5)
├── filtros.py                 # Filtro de filas: condiciones, fórmula y evaluación
├── panel_filtro.py            # Panel de la vista Filtrar
├── recorrido.py               # Recorrido guiado: carteles, pasos y ventana de práctica
├── ejemplo.py                 # Archivos inventados del recorrido
├── piezas.py                  # Tarjetas, tabla y editor que comparten Calidad y Filtrar
├── fechas.py                  # Campo de fecha con calendario
├── dialogos.py                # Ventana «Cambiar campo»
├── calidad.py                 # Reglas de calidad: comprobación, sugerencias e informe
├── panel_calidad.py           # Panel de la vista Calidad
├── comparador.py              # Diferencias entre dos versiones de un QVD, por clave
├── panel_comparar.py          # Panel de la vista Comparar
├── graficos.py                # Histograma y valores más frecuentes
├── ventanas_datos.py          # Gráficos, comparación e información técnica
├── consultas.py               # Consultas SQL sobre los QVD, cruces y exportación
├── base_duckdb.py             # Lote de QVD a una sola base DuckDB
├── corrector.py               # Corrector de consultas: qué está mal, dónde y cómo se arregla
├── panel_consulta.py          # Sección «Consultar»
├── navegacion.py              # Barra de secciones
├── seccion_archivos.py        # Sección «Archivos» y lista lateral
├── seccion_convertir.py       # Sección «Convertir»: opciones y qué se va a escribir
├── limpieza.py                # Limpiezas de textos, números y fechas: operaciones, conversión y sugerencias
├── seccion_limpieza.py        # Vista «Limpieza» de «Preparar salida»
├── revision_limpieza.py       # Ventana «Revisar sugerencias» de Limpieza
├── recetas.py                 # Recetas: guardar, leer y aplicar una configuración
├── constancia.py              # Constancia de conversión y detección de cambios
├── consola.py                 # Entrada de ConversorQVD-consola.exe
├── lector.py                  # Lector de QVD por lotes
├── escritores.py              # Escritores de Parquet y CSV
├── excel.py                   # Escritor y verificación de libros de Excel
├── terminal.py                # Avance y Ctrl+C en la línea de comandos
├── analisis.py                # Estadísticas por campo, vista previa y tamaño estimado
├── registro.py                # Registro de ejecución: tareas, pasos, tiempos y errores
├── actualizacion.py           # Búsqueda e instalación de versiones nuevas desde GitHub
├── convertir_qvd.bat          # Lanzador CLI para Windows (doble clic, arrastrar/soltar o consola)
├── lanzar_gui.bat             # Abre la interfaz gráfica (.exe portable o Python)
├── compilar_portable.py       # Genera la versión portable
├── tests/                     # Pruebas de regresión
├── guia/                      # Scripts que regeneran la guía de uso con datos de ejemplo
├── requirements.txt           # Dependencias de Python
├── CHANGELOG.md               # Cambios por versión
├── Guia_de_uso_ConversorQVD.html  # Guía paso a paso con capturas, para personas no técnicas
└── README.md                  # Esta guía
```

El portable no está incluido en el repositorio: se genera con `compilar_portable.py` (ver [Cómo regenerar el portable](#cómo-regenerar-el-portable)).

---

## Formas de ejecución

### 0. App de escritorio portable (`ConversorQVD.exe`, sin instalación)
Copiá la carpeta `Portable\ConversorQVD\` completa a cualquier computadora con Windows 64 bits y hacé doble clic en `ConversorQVD.exe`. Para usarlo desde una consola, en la misma carpeta está `ConversorQVD-consola.exe`. En `Licencias` están la del programa y las de las bibliotecas que incluye.

Los archivos `.bat` de las formas 1 y 2 son para quien descarga el código: no vienen en el portable. `lanzar_gui.bat` abre la ventana desde ahí.

### 1. Doble clic en CLI (`convertir_qvd.bat`, modo interactivo)
Hacé doble clic sobre `convertir_qvd.bat`. Te va a pedir ruta/carpeta, carpeta de salida, formato (`parquet` o `csv`, con separador y compresión si es CSV) y columnas HTML a limpiar (`Enter`, `auto`, `p` por archivo, o `ARCHIVO:CAMPO`).

### 2. Por línea de comandos (PowerShell o CMD)

```powershell
# Convertir un archivo QVD a Parquet (por defecto)
.\ConversorQVD\convertir_qvd.bat EJEMPLO.qvd

# Convertir una carpeta limpiando HTML solo en NOTAS.DETALLE
.\ConversorQVD\convertir_qvd.bat . --clean-html NOTAS:DETALLE

# Convertir un importe escrito como texto en número y una fecha en fecha
.\ConversorQVD\convertir_qvd.bat VENTAS.qvd --clean IMPORTE=vacios+numero_coma --clean ALTA=fecha

# Exportar a CSV separado por punto y coma, comprimido en ZIP, protegiendo saltos de línea con comillas
.\ConversorQVD\convertir_qvd.bat NOTAS.qvd --format csv --csv-sep ";" --csv-compression zip --clean-html DETALLE

# Una sola fila por venta: la de fecha más reciente. Las provincias, según una tabla de reemplazos
.\ConversorQVD\convertir_qvd.bat VENTAS.qvd --drop-duplicates NRO_VENTA --keep mayor=FECHA --replace PROVINCIA=provincias.csv

# Exportar sin DETALLE solo las notas desde 2024 que no dicen "Finalizado" (genera ..._filtrado.parquet)
.\ConversorQVD\convertir_qvd.bat EJEMPLO.qvd --exclude-columns DETALLE --filter "FECHA >= 2024-01-01" --filter "DETALLE contiene Finalizado" --filter-combine "1 AND NOT 2"

# Solo inspeccionar estructura sin escribir archivo de salida
.\ConversorQVD\convertir_qvd.bat EJEMPLO.qvd --inspect-only
```

El portable incluye `ConversorQVD-consola.exe`, que acepta las mismas opciones y no necesita Python.

### Recetas y tareas programadas

```powershell
# Convertir lo que indica la receta, solo si cambió, y dejar registro
.\ConversorQVD-consola.exe --recipe C:\recetas\ventas.receta.json --only-changed --log C:\recetas\ventas.log

# La misma receta sobre otra carpeta: busca ahí los QVD con el mismo nombre
.\ConversorQVD-consola.exe D:\otra_carpeta --recipe C:\recetas\ventas.receta.json -o D:\salida
```

La receta se guarda desde la ventana (**Recetas → Guardar como receta…**) y es un JSON que se puede editar. En `archivo` se admiten comodines, como `VENTAS_*.qvd`; en ese caso, `ruta` es la carpeta. Un dato mal escrito se rechaza en lugar de ignorarse.

Código de salida: `0` si todo salió bien o no había cambios, `1` si algún archivo falló, falta o no tiene un campo de la receta, y `2` si no pudo empezar.

`--only-changed` compara las opciones, el nivel de verificación y el contenido del QVD y de la salida (con su huella SHA-256) con los de la constancia. Lee los dos archivos enteros: tarda más que mirar la fecha, pero no confunde dos QVD distintos con el mismo nombre. Si se borra la constancia, el archivo se vuelve a convertir.

### Todo a una base DuckDB

```powershell
# Una sola base, con una tabla por QVD
.\ConversorQVD-consola.exe C:\datos --format duckdb -o C:\salida\ventas.duckdb
```

También se puede guardar una receta con ese formato y ejecutarla con `--recipe`. La base se arma de nuevo cada vez y reemplaza a la anterior solo si todos los archivos salieron bien. No se combina con `--only-changed`, `--skip-existing`, `--receipt` ni `--save-report`.

### Control de calidad

```powershell
# Comprobar las reglas de la receta y guardar el informe, sin convertir
.\ConversorQVD-consola.exe --recipe C:\recetas\ventas.receta.json --quality C:\informes\ventas.html
```

Las reglas se arman en **Explorar → Calidad** y se guardan con la receta. Si una regla marca o quita las filas que no cumplen, la conversión con esa receta también lo hace. Termina con `0` si no hay errores, aunque haya avisos, y con `1` si hay algún error, una regla que no se pudo comprobar o un archivo que falta. El informe no incluye valores de los datos; con `--quality-examples` agrega algunos de los que no cumplen. Los nombres de los campos y los valores escritos en las reglas aparecen siempre. Una conversión con `--recipe` no comprueba las reglas.

### Consultas SQL

```powershell
# Ver las primeras filas del resultado
.\ConversorQVD-consola.exe C:\datos --query "SELECT CLIENTE, count(*) AS VENTAS FROM VENTAS GROUP BY ALL"

# Guardar todo el resultado de una consulta escrita en un archivo
.\ConversorQVD-consola.exe C:\datos\VENTAS.qvd C:\datos\CLIENTES.qvd --query cruce.sql -o C:\salida\cruce.parquet

# Consultar solo las filas que cumplen un filtro
.\ConversorQVD-consola.exe C:\datos\VENTAS.qvd --query "SELECT count(*) AS N FROM VENTAS" --filter "IMPORTE > 1000"
```

`--filter` se aplica a todos los archivos indicados. Para un filtro distinto en cada uno, usá `--recipe`: toma los archivos y los filtros de la receta, pero no sus campos ni sus limpiezas.

Cada QVD es una tabla con el nombre del archivo. Los espacios y símbolos del nombre pasan a `_`, y si empieza con un número se le antepone `T_`: `VENTAS 2024.qvd` es `VENTAS_2024`. El formato sale de la extensión: `.parquet`, `.csv`, `.zip`, `.csv.gz`, `.csv.zst`, `.xlsx` o `.duckdb`. Las consultas usan la sintaxis de DuckDB. Solo se admite una consulta de lectura por vez, sin acceso a otros archivos.

### Opciones CLI principales

| Flag | Descripción | Default |
|---|---|---|
| `inputs` | Carpeta(s), archivo `.qvd` o lista de `.qvd` (si se omite, pide por consola). | Interactivo |
| `-o`, `--output-dir` | Carpeta destino para los archivos generados. Con `--format duckdb`, la base. | Misma carpeta de cada `.qvd` |
| `--format` | Formato de salida: `parquet`, `csv`, `xlsx` (Excel) o `duckdb` (una sola base). | `parquet` |
| `--compression` | Compresión Parquet: `zstd`, `snappy`, `gzip`, `none`. `gzip` tarda unas cuatro veces más que `zstd` y ocupa casi lo mismo. | `zstd` |
| `--csv-sep` | Separador CSV: un símbolo o `TAB`. No admite letras, números, espacios, comillas ni `.` `+` `-` `:`. | `;` |
| `--csv-compression` | Compresión CSV: `none` (`.csv`), `zip` (`.zip`), `gzip` (`.csv.gz`), `zstd` (`.csv.zst`). | `none` |
| `--csv-quoting` | Comillas CSV: `needed` (texto/saltos de línea) o `all_valid` (todos los valores). | `needed` |
| `--clean-html` | Genera `<COL>_LIMPIO` sin HTML: `auto`, `COL` o `ARCHIVO:COL`. | Desactivado |
| `--clean` | `CAMPO=LIMPIEZA+LIMPIEZA`, se puede repetir. Limpiezas: `html`, `invisibles`, `saltos`, `extremos`, `repetidos`, `vacios`, `mayusculas`, `minusculas`, `titulo`, `tildes`, `digitos`, `solo_cuit`, `solo_email`, `numero_coma`, `numero_punto`, `numero_mixto`, `fecha`, `logico`, `texto`, `sin_hora`, `atipicos_vacios`, `atipicos_limite`, `redondear_0`, `redondear_2`, `completar_media`, `completar_mediana`, `completar_moda`, `completar=VALOR`. | Desactivado |
| `--replace` | `CAMPO=TABLA.csv`, se puede repetir. Un CSV con dos columnas: lo que dice y lo que debe decir. Genera `<CAMPO>_LIMPIO`. | Desactivado |
| `--drop-duplicates` | `CAMPO,CAMPO`: deja una sola de las filas que los repiten. Con `*`, la fila completa. | Desactivado |
| `--mark-duplicates` | `CAMPO,CAMPO` o `*`: no quita filas; agrega `REPETIDA`, verdadera en las que sobran. | Desactivado |
| `--mark-outliers` | `CAMPO,CAMPO`: no quita filas; agrega `ATIPICO`, verdadera en las que tienen un valor atípico. | Desactivado |
| `--keep` | Cuál de las repetidas queda: `primera`, `ultima` o `mayor=CAMPO`. | `primera` |
| `--drop-outliers` | `CAMPO,CAMPO`: quita las filas con valores atípicos en esos campos numéricos. | Desactivado |
| `--drop-original` | Busca repetidas y atípicos en los valores originales, sin las limpiezas. | Desactivado |
| `--columns` | Campos a exportar, separados por coma. | todos |
| `--exclude-columns` | Campos que no se exportan. Se pueden usar igual en `--filter`. | — |
| `--filter` | Condición para filtrar filas; se puede repetir. Formas: `CAMPO > valor` (también `>=`, `<`, `<=`, `=`, `!=`), `CAMPO contiene texto`, `empieza`, `termina`, `CAMPO entre A y B`, `CAMPO lista A;B;C`, `CAMPO vacio`, `CAMPO no vacio`. | — |
| `--filter-combine` | Cómo se combinan, por número: `"1 AND NOT (2 OR 3)"`. | todas |
| `--rename` | `CAMPO=NUEVO`: cambia el nombre en la salida. Se puede repetir. | — |
| `--dual` | `CAMPO=texto`, `numero` o `ambos`: qué exportar de un campo que guarda número y texto. Se puede repetir. | `texto` |
| `--query` | Consulta SQL o archivo `.sql` sobre los QVD indicados. Con `-o`, guarda el resultado en ese archivo. | — |
| `--recipe` | Receta a ejecutar. No se combina con las opciones que ya guarda la receta. | — |
| `--quality` | Con `--recipe`: comprueba las reglas de calidad y guarda el informe `.html`, sin convertir. | — |
| `--quality-examples` | Con `--quality`: agrega al informe algunos valores que no cumplen. | Desactivado |
| `--only-changed` | Omitir los QVD que no cambiaron. Compara el contenido. | Desactivado |
| `--receipt` | Guardar `<salida>.constancia.json` junto a cada salida. | Desactivado |
| `--log` | Agregar todo lo que se muestra a un archivo de texto, sin los valores de los datos. | — |
| `--include-values` | Incluir esos valores (filtros, ejemplos, diferencias) en `--log`, `--save-report` y `--receipt`. | Desactivado |
| `--csv-decimal-comma` | En el CSV, decimales con coma (`1234,5`), como los espera Excel en español. | Desactivado |
| `--csv-safe-formulas` | En el CSV, un apóstrofo delante de los textos que Excel tomaría por una fórmula. | Desactivado |
| `--workers` | Núcleos a usar: `0` todos, `1` uno solo, `N` como máximo N. | `0` (todos) |
| `-r`, `--recursive` | Buscar `.qvd` recursivamente en subcarpetas. | Desactivado |
| `--skip-existing` | Omitir si la salida ya existe. | Desactivado |
| `--inspect-only` | Solo inspecciona sin escribir salida. | Desactivado |
| `--skip-verify` | Omitir verificación QVD vs archivo de salida. | Desactivado |
| `--verify-full` | Comparar todas las filas y campos de la salida, en lugar de una muestra. | Desactivado |
| `--skip-profile` | Omitir resumen/perfilado de campos. | Desactivado |
| `--version` | Muestra la versión. | |
| `--save-report` | Guardar `<nombre>.report.json` junto a cada salida. | Desactivado |

**Códigos de salida:** 0 si todo salió bien; 1 si algún archivo falló; 2 si no pudo empezar, por ejemplo por una opción mal escrita; 130 si se detuvo con Ctrl+C. Al detenerlo, lo que estaba en curso no se guarda y los archivos ya terminados quedan.

**Avance:** en una ventana de consola se ve cuántas filas lleva y cuánto falta. Si la salida se guarda en un archivo o es una tarea programada, no se muestra.

**CSV de un solo campo:** cada valor nulo es una línea vacía, y algunos programas la saltean. Se avisa al convertir.

**Nombres repetidos:** si varios `.qvd` con el mismo nombre van a la misma carpeta de salida, se agrega la carpeta de origen (`VENTAS__2024.parquet`, `VENTAS__2025.parquet`) para que no se reemplacen entre sí.

**Opciones recordadas:** al cerrar, la interfaz gráfica guarda la carpeta de salida, el formato con sus opciones, el tamaño de la ventana y el ancho de la lista de archivos en `%APPDATA%\ConversorQVD`. Para volver a los valores iniciales, borrá esa carpeta.

**Salidas existentes:** la interfaz gráfica pregunta si reemplazar u omitir. La línea de comandos las reemplaza, salvo que se use `--skip-existing`. Si se cancela una conversión, la salida anterior queda intacta. Si la verificación encuentra diferencias, la salida nueva se guarda aparte, con `.con_diferencias` en el nombre, y la anterior tampoco se toca.

---

### Si aparece «Windows protegió su PC»

El ejecutable no tiene firma digital. Para evitar el aviso, antes de descomprimir el ZIP: clic derecho → **Propiedades** → tildar **Desbloquear** → **Aceptar**. Si ya apareció: **Más información** → **Ejecutar de todas formas**. Hacelo solo con el ZIP bajado de la [página de releases](https://github.com/mauroac78/ConversorQVD/releases/latest).

## Cómo instalar desde código fuente en otra computadora

Si querés correr los `.py` sin usar `Portable\ConversorQVD\`:

```bat
cd /d "C:\ruta\a\ConversorQVD"
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

*(Para entornos offline o detrás de proxy corporativo podés descargar los `.whl` con `pip download -r requirements.txt -d wheels --only-binary=:all:` e instalar con `--no-index --find-links=wheels`.)*

---

## Cómo regenerar el portable

Desde la carpeta `ConversorQVD`, con CPython 3.11 de 64 bits (no Anaconda, para que el paquete quede liviano):

```bat
py -3.11 compilar_portable.py --prueba C:\ruta\EJEMPLO.qvd
```

El resultado queda en `%TEMP%\cqvd_build\dist\ConversorQVD`. El script quita los componentes que la aplicación no usa, informa el peso, avisa desde 300 MB y se detiene si supera los 500 MB. Para publicarlo, cerrá ConversorQVD y reemplazá con él el contenido de `Portable\ConversorQVD`.

Para cambiar el número de versión, editá `__version__` en `conversor_qvd.py` antes de compilar, y actualizá `CHANGELOG.md` y este archivo.

Las pruebas de regresión no necesitan ningún archivo: crean sus propios QVD con datos inventados y corren sin mostrar ventanas.

```bat
python tests\test_regresiones_ui.py
```

Para terminar antes, se pueden lanzar por partes a la vez: `--parte=1/4`, `--parte=2/4`, etc. Con `--solo=test_recetas,test_filtro_cli` se corren solo esas.

---

## Licencia

ConversorQVD se distribuye bajo la [GNU General Public License v3.0](LICENSE). El portable incluye bibliotecas de terceros, como PyQt5 (GPL v3), PyArrow, DuckDB y NumPy, que conservan sus propias licencias.
