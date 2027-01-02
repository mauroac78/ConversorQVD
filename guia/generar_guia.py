"""Arma la guía de uso en un solo HTML con las capturas incrustadas. Uso: python generar_guia.py CARPETA_IMG DESTINO.html"""
import base64
import re
import sys
from pathlib import Path

IMG, DESTINO = Path(sys.argv[1]), Path(sys.argv[2])


def img(nombre: str, alt: str, ancho: str = "") -> str:
    datos = base64.b64encode((IMG / f"{nombre}.png").read_bytes()).decode()
    estilo = f' style="max-width:{ancho}"' if ancho else ""
    return (
        f'<figure><img src="data:image/png;base64,{datos}" alt="{alt}"{estilo} '
        f'title="Hacé clic para ampliar"><figcaption>{alt}</figcaption></figure>'
    )


def leyenda(*items: str) -> str:
    filas = "".join(f'<li><span class="n">{i}</span><div>{t}</div></li>' for i, t in enumerate(items, 1))
    return f'<ol class="leyenda">{filas}</ol>'


VERSION = re.search(r'__version__ = "([^"]+)"', (Path(__file__).resolve().parent.parent / "conversor_qvd.py").read_text(encoding="utf-8"))[1]
CUERPO = f"""
<section id="que-es">
  <h2>¿Qué es ConversorQVD?</h2>
  <p>Los archivos <b>.qvd</b> guardan tablas de datos de <b>QlikView</b>. Para abrirlos hace falta QlikView, y
  ningún otro programa los lee: ni Excel, ni Power BI, ni la mayoría de las herramientas de análisis.</p>
  <p><b>ConversorQVD transforma esos archivos en formatos que sí se pueden abrir en cualquier lado</b>, sin
  instalar QlikView y sin saber programar. Elegís los archivos, tocás un botón y obtenés una copia de los datos en
  el formato que necesites.</p>
  <div class="tarjetas">
    <div><b>1. Elegís</b><span>los archivos .qvd que querés convertir.</span></div>
    <div><b>2. Convertís</b><span>a Parquet, CSV, Excel o DuckDB, con un clic.</span></div>
    <div><b>3. Revisás</b><span>que los datos hayan quedado iguales al original.</span></div>
  </div>
  <div class="nota ok"><b>Tus archivos originales nunca se modifican.</b> La aplicación solo los lee y guarda
  el resultado en un archivo nuevo.</div>

  <h3>¿Qué puede hacer?</h3>
  <ul>
    <li><b>Convertir muchos archivos a la vez</b>, incluso de varios gigabytes, sin trabar la computadora.</li>
    <li><b>Comprobar el resultado:</b> compara la copia con el original y avisa si encuentra alguna diferencia.</li>
    <li><b>Limpiar los datos:</b> quitar espacios y etiquetas HTML, convertir importes como <code>$ 1.234,56</code> en
    números que se puedan sumar, o completar los vacíos.</li>
    <li><b>Exportar solo una parte:</b> las columnas y las filas que elijas.</li>
    <li><b>Controlar la calidad de los datos:</b> campos vacíos, valores repetidos o fechas imposibles.</li>
    <li><b>Consultar los archivos</b> sin convertirlos: contar, buscar duplicados y cruzar dos o más.</li>
    <li><b>Repetir una conversión</b> siempre igual, con una receta guardada, incluso de forma programada.</li>
    <li><b>Describir cada columna:</b> qué tipo de dato tiene, cuántos valores vacíos hay y cuál sería el tipo
    más adecuado.</li>
  </ul>
</section>

<section id="abrir">
  <h2>Antes de empezar</h2>
  <h3>Cómo abrir la aplicación</h3>
  <p>ConversorQVD no se instala. Viene en una carpeta llamada <code>ConversorQVD</code> que contiene el programa
  <b>ConversorQVD.exe</b>, una subcarpeta <b>_internal</b> y esta guía. También trae <b>ConversorQVD-consola.exe</b>, que solo
  se usa para <a href="#recetas">programar conversiones</a>. Si no la tenés, descargá el archivo
  <code>ConversorQVD-…-portable-win64.zip</code> de la última versión en
  <a href="https://github.com/mauroac78/ConversorQVD/releases/latest">la página de descargas</a> y descomprimilo.</p>
  <ol>
    <li>Copiá la carpeta <code>ConversorQVD</code> <b>completa</b>, con la guía incluida, a tu computadora, por ejemplo al Escritorio o a
    Documentos.</li>
    <li>Abrí la carpeta y hacé doble clic en <b>ConversorQVD.exe</b>.</li>
  </ol>
  <div class="nota aviso"><b>No separes el programa de la carpeta <code>_internal</code>.</b> Si copiás solo el
  <code>.exe</code>, no va a abrir. Para tener un acceso rápido, hacé clic derecho sobre el <code>.exe</code> y
  elegí <i>Mostrar más opciones → Enviar a → Escritorio (crear acceso directo)</i>.</div>
  <h3>Si aparece «Windows protegió su PC»</h3>
  <p>Windows muestra ese aviso porque el programa se descargó de internet y no tiene firma digital. No significa
  que haya encontrado un virus.</p>
  <ul>
    <li><b>Para evitarlo:</b> antes de descomprimir, hacé clic derecho en el ZIP, elegí <b>Propiedades</b>, tildá
    <b>Desbloquear</b> y apretá <b>Aceptar</b>. Después descomprimilo.</li>
    <li><b>Si ya apareció:</b> apretá <b>Ejecutar de todas formas</b>. Si no ves ese botón, primero hacé clic en
    <b>Más información</b>.</li>
  </ul>
  <p>Hacelo solo si bajaste el ZIP de <a href="https://github.com/mauroac78/ConversorQVD/releases/latest">la página
  de descargas</a>. En una computadora del trabajo, consultá antes con el área de sistemas.</p>
  <p class="requisitos">Requisitos: Windows de 64 bits. No hace falta instalar nada más.</p>

  <h3>La pantalla principal</h3>
  <p>Arriba están las seis secciones de la aplicación. Para una conversión simple alcanzan tres: <b>Archivos</b>,
  <b>Convertir</b> y <b>Resultados</b>.</p>
  <table class="etiquetas">
    <tr><td><b>Archivos</b></td><td>Elegís qué archivos convertir.</td></tr>
    <tr><td><b>Explorar</b></td><td>Opcional. Mirás qué tiene cada archivo, sin cambiar nada.</td></tr>
    <tr><td><b>Preparar salida</b></td><td>Opcional. Elegís qué columnas y qué filas exportar, y con qué nombres.</td></tr>
    <tr><td><b>Consultar</b></td><td>Opcional. Hacés preguntas sobre los archivos.</td></tr>
    <tr><td><b>Convertir</b></td><td>Elegís el formato y la carpeta, revisás qué se va a escribir y convertís.</td></tr>
    <tr><td><b>Resultados</b></td><td>Comprobás cómo salió.</td></tr>
  </table>
  <p>Al abrirla se ve así:</p>
  {img("01_inicio", "La pantalla principal, todavía sin archivos.")}
  {leyenda(
      "<b>Secciones.</b> Podés pasar de una a otra en cualquier orden, con un clic o con <b>Ctrl+Tab</b>.",
      "<b>Archivos…</b> y <b>Carpeta…</b> sirven para elegir qué convertir.",
      "<b>Lista de archivos.</b> También podés arrastrar archivos o carpetas desde el Explorador de Windows y "
      "soltarlos en cualquier parte de la ventana. La lista queda a la vista en todas las secciones, menos en Consultar.",
      "<b>La flecha</b> oculta la lista y deja más lugar para las tablas. Con otro clic, vuelve. Los paneles de la derecha, como "
      "el de los gráficos o el editor de reglas, tienen una igual. También podés cambiarle el "
      "ancho arrastrando su borde derecho.",
      "<b>Recetas:</b> guarda la configuración para repetirla. Mirá <a href='#recetas'>Repetir una conversión</a>.",
      "<b>Ayuda:</b> un resumen de cómo se usa, el <a href='#recorrido'>recorrido guiado</a> y la búsqueda de versiones nuevas.",
  )}

  <h3 id="recorrido">El recorrido guiado</h3>
  <p>La primera vez que abrís la aplicación, te ofrece un recorrido. Muestra cada paso con carteles y flechas, desde agregar
  los archivos hasta los que se generan. Si elegís <b>Ahora no</b>, queda en <b>Ayuda → Recorrido guiado</b>. En
  <b>Ayuda → Recorrido por sección</b> podés ver solo una parte.</p>
  {img("29_recorrido", "Un paso del recorrido: el cartel explica la parte iluminada.")}
  <table class="etiquetas">
    <tr><td><b>Consejo</b></td><td>Verde. Explica para qué sirve algo y cómo se usa.</td></tr>
    <tr><td><b>Atención</b></td><td>Amarillo. Avisa algo que conviene saber, porque cambia el resultado.</td></tr>
    <tr><td><b>Cuidado</b></td><td>Rojo. Señala lo que puede hacerte perder lo que preparaste, reemplazar un archivo o llevarte a un número
    equivocado.</td></tr>
  </table>
  <p>La sección y la vista en las que está cada paso se ven en blanco, y el cartel también las nombra.</p>
  <p>Avanzá con <b>Siguiente</b> y volvé con <b>Anterior</b>, o usá las flechas del teclado. Con <b>Salir</b> o <b>Esc</b> lo
  terminás en cualquier momento.</p>
  {img("30_recorrido_final", "Cerca del final, los archivos que se acaban de generar.")}
  <div class="nota ok"><b>Es una práctica.</b> Usa archivos inventados, en una ventana aparte: tu lista y tus opciones no
  cambian. La conversión es real, y al terminar se borra todo lo que se generó.</div>
</section>

<section id="paso1">
  <h2><span class="paso">Paso 1</span> Agregar los archivos</h2>
  <p>En la sección <b>Archivos</b>, usá <b>Archivos…</b> para elegir uno o varios <code>.qvd</code>, o <b>Carpeta…</b> para agregar todos
  los que haya en una carpeta. También podés arrastrarlos desde el Explorador.</p>
  {img("02_archivos", "Dos archivos cargados, listos para convertir.")}
  {leyenda(
      "<b>Incluir:</b> destildá un archivo para dejarlo en la lista sin convertirlo.",
      "<b>Subcarpetas:</b> si la tildás antes de usar <i>Carpeta…</i>, también se buscan archivos dentro de las "
      "carpetas que estén adentro.",
      "<b>Quitar</b> saca de la lista el archivo seleccionado, y <b>Vaciar lista</b> los saca a todos. Si preparaste "
      "filtros, limpiezas o reglas, pregunta antes y dice qué se pierde. Ninguno de los dos borra archivos de tu computadora.",
      "<b>Totales:</b> cuántos archivos cargaste, cuántos se van a convertir, cuántos tienen un filtro y cuántas filas suman.",
      "<b>Configuración por archivo:</b> qué va a salir de cada uno. En <b>Cambios</b> se anota lo que le hayas modificado. "
      "Con doble clic se abre en <b>Preparar salida</b>.",
      "Abajo se resume lo que se va a convertir: cantidad de archivos, filas totales y tamaño.",
      "<b>Ir a Convertir</b> pasa a la sección donde se elige el formato y la carpeta.",
  )}
  <div class="nota">Si un archivo está dañado o incompleto, la aplicación lo avisa apenas lo agregás.</div>
</section>

<section id="conocer">
  <h2>Conocer los datos antes de convertir <span class="opcional">opcional</span></h2>
  <p>La sección <b>Explorar</b> muestra el archivo elegido en la lista de cinco maneras: <b>Vista previa</b>,
  <b>Estadísticas</b>, <a href="#calidad">Calidad</a>, <b>Información técnica</b> y <a href="#comparar">Comparar</a>. Nada de lo que hagas ahí modifica el
  <code>.qvd</code> ni la conversión.</p>
  {img("13_estadisticas", "Estadísticas de cada campo, calculadas sobre todas las filas.")}
  {leyenda(
      "<b>Estadísticas</b> muestra un resumen de cada campo.",
      "<b>Calcular</b> lo genera para el archivo seleccionado. En archivos de varios gigabytes puede tardar cerca "
      "de un minuto; se puede cancelar.",
      "<b>Aviso:</b> señala los campos vacíos, los que tienen un solo valor y los que podrían ser clave, porque no "
      "se repiten nunca.",
      "<b>Nulos:</b> cantidad de filas sin valor y su porcentaje.",
      "Al lado de la tabla se dibuja el campo elegido. <b>Ampliar gráficos</b> abre una ventana con todos. También se abre con "
      "doble clic en un campo.",
      "<b>Comparar</b> busca diferencias con las estadísticas de otro archivo de la lista: campos que faltan, más "
      "valores vacíos u otro promedio. Para ver qué filas y qué valores cambiaron, usá la vista <a href='#comparar'>Comparar</a>.",
      "<b>Exportar…</b> guarda la tabla en CSV, para Excel, o en una página HTML.",
      "<b>La flecha</b> oculta el panel de la derecha y le da el lugar a la tabla.",
  )}
  <div class="nota">La misma flecha está en <b>Calidad</b>, <b>Comparar</b>, <b>Filtrar</b> y <b>Limpieza</b>. También se usa con <b>Ctrl+Mayús+B</b>. Cada
  vista recuerda cómo la dejaste. Al agregar una regla o una condición, o con doble clic en una fila, el panel vuelve solo.</div>
  <table class="etiquetas">
    <tr><td><b>Números</b></td><td>Mínimo, mediana, promedio, máximo, ceros y negativos.</td></tr>
    <tr><td><b>Fechas</b></td><td>Primera y última fecha, en Mínimo y Máximo.</td></tr>
    <tr><td><b>Textos</b></td><td>Largo del texto más corto y del más largo, en caracteres, y textos vacíos (sin caracteres o solo con espacios).</td></tr>
    <tr><td><b>Todos</b></td><td>Valores distintos, nulos y el valor que más se repite.</td></tr>
  </table>
  <h3>Los gráficos de un campo</h3>
  {img("22_graficos", "Cuándo se dieron de alta los productos.", "720px")}
  {leyenda(
      "Elegí el <b>campo</b> en la lista, con el mouse o con las flechas del teclado.",
      "La <b>distribución</b> muestra cuántas filas hay en cada tramo de números o en cada período. Dejá el mouse sobre "
      "una barra para ver el dato exacto.",
      "Los <b>valores más frecuentes</b>, hasta 20, con su cantidad de filas y su porcentaje. El porcentaje es siempre sobre "
      "las filas con dato: si hay vacías, se indica cuántas.",
  )}
  <p>Si hay valores muy alejados del resto, como una fecha del año 9999, se juntan en una <b>barra más clara</b> en la punta.
  Suelen ser errores de carga: vale la pena mirarlos.</p>
  <h3>Las primeras filas</h3>
  {img("14_previa", "Vista previa de las primeras 100 filas.")}
  {leyenda(
      "<b>Vista previa</b> lee las primeras filas del original en el momento, sin convertir.",
      "Cada columna muestra el tipo de dato. Con un clic en el encabezado, las filas que se ven se ordenan de mayor a "
      "menor; con otro, al revés, y con el tercero vuelven a su orden. No cambia la conversión. "
      "Dejá el mouse sobre un texto largo para leerlo completo.",
  )}
  <p>Para ver cómo va a quedar el archivo convertido, usá <a href="#parte">Vista de salida</a>.</p>
  <h3>De dónde salió el archivo</h3>
  {img("24_tecnica", "Información técnica de un archivo.")}
  {leyenda(
      "<b>Información técnica</b> muestra cuándo se generó el QVD, qué documento de QlikView lo creó, de dónde salieron los "
      "datos y cuánto ocupa cada campo. Es lo que el archivo trae anotado: puede faltar algún dato, como en este ejemplo.",
      "<b>Copiar</b> copia esos datos para pegarlos en un correo o en una planilla.",
  )}
  <div class="nota">Las estadísticas exportadas incluyen valores reales, como el mínimo, el máximo y el más
  frecuente. Tenelo en cuenta antes de compartirlas.</div>
</section>

<section id="parte">
  <h2>Exportar solo una parte <span class="opcional">opcional</span></h2>
  <p>Si no necesitás el archivo completo, en la sección <b>Preparar salida</b> podés elegir qué columnas y qué filas van a
  la salida. Cada archivo de la lista tiene su propia selección: elegilo primero a la izquierda.</p>
  <h3>Elegir columnas</h3>
  {img("16_exportar", "COD_PRODUCTO y COD_DEPOSITO no se van a exportar.")}
  {leyenda(
      "<b>Exportar:</b> destildá las columnas que no necesites. Al principio están todas tildadas.",
      "Las que no se exportan aparecen <b>tachadas</b>. Igual podés usarlas para filtrar, o exportar solo su versión "
      "_LIMPIO.",
      "<b>Nombre en la salida:</b> doble clic para cambiarlo.",
      "En <b>Más</b>, <b>Exportar ninguno</b> y <b>Exportar todos</b> cambian todas juntas: sirve para tildar después unas pocas. "
      "También podés elegir varias con <b>Ctrl</b> o <b>Mayús</b> y usar <b>Exportar</b> o <b>No exportar</b>.",
      "Debajo del nombre del archivo se anotan sus cambios: columnas <b>sin exportar</b>, <b>cambiadas</b> o <b>con limpieza</b>, "
      "y si está <b>Con filtro</b>.",
  )}
  <h3>Cambiar el nombre de una columna</h3>
  <p>Hacé doble clic en <b>Nombre en la salida</b>, o apretá <b>F2</b>, escribí el nombre nuevo y apretá <b>Enter</b>. Se usa
  solo en la salida. Si lo dejás vacío, vuelve el original.</p>
  <h3>Columnas con un número y un texto</h3>
  {img("18_campo", "Un campo que guarda, en cada valor, un número y un texto.", "460px")}
  <p>Algunas columnas de QlikView guardan <b>dos cosas en cada valor</b>: un número, como <code>1234,5</code>, y el texto con
  el que se muestra, como <code>$ 1.234,50</code>. Normalmente se exporta el texto. En esas columnas, elegí la fila y usá <b>Cambiar campo…</b>: la ventana
  permite elegir <b>el número</b>, que sirve para sumar y ordenar, o <b>los dos</b>, y entonces se agrega una columna
  terminada en <b>_NUMERO</b>.</p>
  <div class="nota">La columna <b>Se genera</b> muestra cómo va a salir cada campo que cambiaste.</div>
  <h3>Filtrar filas</h3>
  {img("17_filtrar", "Productos dados de alta después del 01/01/2021, salvo los clásicos y los de más de 50.000.")}
  {leyenda(
      "<b>Filtrar</b> abre las condiciones del archivo seleccionado.",
      "<b>Tarjetas:</b> cuántas filas tiene el archivo, cuántas cumplen el filtro y cuántas quedan fuera.",
      "<b>+ Condición</b> agrega una. Podés poner todas las que necesites.",
      "<b>Contar filas</b> calcula cuántas cumplen, sin convertir.",
      "<b>Condiciones:</b> están numeradas, y <b>Cumplen</b> dice cuántas filas cumple cada una por sí sola.",
      "<b>Editar condición:</b> campo, comparación y valor de la elegida en la tabla. Los textos no distinguen mayúsculas ni "
      "acentos: <i>clasico</i> encuentra <i>Clásico</i>. Para que los distinga, tildá <b>Coincidencia exacta</b>.",
      "<b>Combinar:</b> todas las condiciones, alguna, o una fórmula con sus números. Aparece cuando hay más de una. Debajo "
      "se explica en palabras qué filas se incluyen.",
      "<b>Filas incluidas:</b> las primeras que cumplen, con los valores originales. <b>Ver salida preparada</b> las muestra "
      "con los campos y las limpiezas elegidos.",
  )}
  <table class="etiquetas">
    <tr><td><b>1 Y 2</b></td><td>Se cumplen las dos.</td></tr>
    <tr><td><b>1 O 2</b></td><td>Se cumple al menos una.</td></tr>
    <tr><td><b>NO 1</b></td><td>No se cumple. Incluye las filas donde ese campo está vacío.</td></tr>
    <tr><td><b>1 Y NO (2 O 3)</b></td><td>Se cumple la primera, y ninguna de las otras dos.</td></tr>
    <tr><td><b>Fechas</b></td><td>Al hacer clic se abre un calendario, y también podés escribir: las barras se ponen solas.
        Para el 31/12/2024, escribí 31122024.
        <i>Es posterior a</i> no incluye ese día; <i>desde</i> y <i>hasta</i>, sí.</td></tr>
    <tr><td><b>Está en la lista</b></td><td>Para pegar muchos valores juntos, por ejemplo una columna de Excel.</td></tr>
  </table>
  <div class="nota ok">El archivo que se genera termina en <b>_filtrado</b>, por ejemplo
  <code>PRODUCTOS_filtrado.parquet</code>, así que no reemplaza a uno completo. Si ninguna fila cumple, no se crea y
  la aplicación lo avisa.</div>
  <h3>Ver cómo va a quedar</h3>
  {img("25_salida", "Sin dos columnas, y con DESCRIPCION convertida en PRODUCTO.")}
  {leyenda(
      "<b>Vista de salida</b> aplica todo lo que elegiste, sin convertir.",
      "Las primeras 100 filas tal como van a salir: con las columnas y los nombres elegidos, los filtros y las versiones "
      "<b>_LIMPIO</b>. Arriba se resumen las limpiezas y el filtro aplicados.",
  )}
  <p>Los campos y los filtros se pierden al cerrar la aplicación, salvo que los guardes en una
  <a href="#recetas">receta</a>. Las <b>Estadísticas</b> siempre son del archivo completo. Si limpiaste algún campo,
  incluyen también su columna <b>_LIMPIO</b>.</p>
</section>

<section id="paso2">
  <h2><span class="paso">Paso 2</span> Limpiar los datos <span class="opcional">opcional</span></h2>
  <p>A veces un dato está, pero escrito de una forma que no se puede usar: un importe con el signo <code>$</code>, un nombre con
  espacios de más o una nota con etiquetas HTML, como <code>&lt;p&gt;Se recibió la nota&lt;/p&gt;</code>. O falta: hay vacíos en una
  columna de números. Se arregla en <b>Preparar salida → Limpieza</b>, antes de convertir. Si tus datos ya están bien, salteá este
  paso.</p>
  {img("03_limpieza", "IMPORTE pasa de texto a número. Un valor, «a convenir», no se puede convertir.")}
  {leyenda(
      "<b>Limpieza</b> muestra todos los campos: textos, números y fechas. Elegí uno, o varios con <b>Ctrl</b> o <b>Mayús</b>.",
      "<b>Todos, con cambios o con avisos:</b> qué campos se ven. Los que tienen avisos son los que hay que mirar.",
      "<b>Más:</b> buscar etiquetas HTML, en este archivo o en todos los incluidos, y quitar todas las limpiezas.",
      "<b>Revisar sugerencias</b> abre la ventana que se explica más abajo.",
      "<b>Revisión:</b> si el campo está listo, si hay algo sugerido o si algún valor no se puede convertir. Donde dice «Se "
      "sugiere», todavía no se aplicó nada. Podés aplicarlo o <b>Descartar la sugerencia</b>; lo que quitás no se vuelve a sugerir.",
      "<b>Antes y después:</b> los valores de una muestra. Lo que <b>no se puede convertir</b> va primero.",
      "<b>Acciones aplicadas</b>, en el orden en que se hacen. Con la <b>✕</b> se quitan.",
      "<b>Agregar acción…</b> abre un buscador con las que sirven para ese campo. Entiende otras palabras, como <i>pesos</i> o "
      "<i>promedio</i>.",
      "<b>Columnas de salida:</b> el original y la copia limpia, o solo la copia. Si el campo no tiene acciones, exportarlo o no.",
      "<b>Ver salida preparada</b> muestra las primeras filas tal como van a quedar.",
  )}
  <h3>Qué se puede hacer con cada campo</h3>
  {img("03d_acciones", "El buscador de acciones de un campo de texto: las sugeridas primero, y después por categoría, cada una con su color.", "350px")}
  <p><b>Agregar acción…</b> muestra solo las que sirven para el tipo del campo. Se pueden combinar, y se hacen siempre en el mismo
  orden: primero se limpia el texto, después se convierte y al final se completan los vacíos.</p>
  <table class="etiquetas">
    <tr><td><b>Textos: ordenar</b></td><td>Quitar espacios de los extremos o repetidos, etiquetas HTML, tildes y caracteres que no se ven;
    unir en un solo renglón, y pasar a mayúsculas, a minúsculas o a Cada Palabra.</td></tr>
    <tr><td><b>Textos: «sin dato»</b></td><td>Deja vacío lo que dice N/A, S/D, NULL o un guion solo.</td></tr>
    <tr><td><b>Textos: solo los dígitos</b></td><td><code>30-12345678-9</code> pasa a ser <code>30123456789</code>. Sirve para cruzar
    archivos que escriben igual número de distinta forma. Sigue siendo un texto, así que no pierde los ceros de adelante.</td></tr>
    <tr><td><b>Cambiar el tipo de dato</b></td><td>A número, a fecha, a verdadero o falso (<code>Sí</code>/<code>No</code>, <code>S</code>/<code>N</code>,
    <code>1</code>/<code>0</code>) o a texto. También se elige en <b>Tipo de dato</b>, en el panel de la derecha. Después de convertir, el campo admite también las acciones de su
    nuevo tipo: por ejemplo, pasar a número y completar con el promedio.</td></tr>
    <tr><td><b>Textos: reemplazar valores</b></td><td>Cambia unos valores por otros, con una tabla. Está explicado más abajo.</td></tr>
    <tr><td><b>Números: redondear</b></td><td>A entero o a 2 decimales. El medio va hacia arriba: 2,345 pasa a ser 2,35.</td></tr>
    <tr><td><b>Números: atípicos</b></td><td>Los valores que se alejan mucho del resto. <b>Vaciar</b> los quita; <b>llevar al límite</b> los
    cambia por el valor más alto o más bajo esperable. Si la mitad de las filas vale lo mismo, no cambia nada.</td></tr>
    <tr><td><b>Fechas: quitar la hora</b></td><td><code>31/12/2024 14:30</code> pasa a ser <code>31/12/2024</code>.</td></tr>
  </table>
  <h3>Completar los vacíos</h3>
  {img("03c_completar", "DESCUENTO tiene filas sin dato, y se completan con la mediana.")}
  {leyenda(
      "Elegí el campo. Acá, <b>DESCUENTO</b>.",
      "Con <b>Agregar acción…</b>, elegí con qué completar. Se puede cambiar por otra: queda una sola.",
      "<b>Completado</b> marca los vacíos y el valor que van a tener. Mientras se leen todas las filas dice <b>Calculando…</b>",
      "Conviene dejar <b>Original y copia</b>, para poder distinguir después qué filas estaban vacías.",
  )}
  <table class="etiquetas">
    <tr><td><b>Promedio</b></td><td>Para números parejos. Unos pocos valores enormes lo mueven mucho.</td></tr>
    <tr><td><b>Mediana</b></td><td>El valor del medio, si se ordenan todos. Conviene cuando hay importes muy distintos entre sí.</td></tr>
    <tr><td><b>Más frecuente</b></td><td>El que más se repite, también llamado moda. Sirve además para textos y fechas. Si hay empate, usa el
    menor.</td></tr>
    <tr><td><b>Valor anterior</b></td><td>El de la fila de arriba que tenga dato. Sirve si el dato está escrito una sola vez, en la primera fila de
    cada grupo. Se usa el orden del archivo.</td></tr>
    <tr><td><b>Valor fijo</b></td><td>El que escribas: 0, <i>Sin dato</i> o una fecha.</td></tr>
  </table>
  <div class="nota">El promedio, la mediana, el más frecuente y los atípicos se calculan con <b>todas las filas del archivo</b>, aunque
  tengas un filtro. El valor usado queda anotado en el <b>Registro</b>.</div>
  <div class="nota aviso">Completar <b>agrega un dato que no estaba</b>, y cambia las sumas y los promedios que hagas después. Usalo solo si
  corresponde para lo que estás analizando.</div>
  <h3>Reemplazar valores</h3>
  <p>Cuando lo mismo está escrito de varias formas, como <code>CORDOBA</code> y <code>Córdoba</code>, o hay códigos que querés ver con su
  nombre. Elegí el campo y, en <b>Agregar acción…</b>, <b>Reemplazar valores</b>.</p>
  {img("03e_reemplazar", "Provincias inventadas, escritas de varias formas.")}
  {leyenda(
      "<b>Dice:</b> cada valor del campo, de más a menos frecuente, después de las otras limpiezas.",
      "<b>Debe decir:</b> el valor correcto. Lo que dejes en blanco no cambia; para dejarlo sin dato, escribí <i>(vacío)</i>.",
      "<b>Parecido a:</b> otro valor que se distingue solo por mayúsculas, tildes, espacios o signos. Es una sugerencia.",
      "<b>Aceptar los parecidos</b> los copia a <b>Debe decir</b>. Revisalos: a veces son cosas distintas.",
      "<b>Los demás valores:</b> quedan como están, quedan vacíos o se cambian todos por uno, como <i>Otros</i>.",
      "<b>Cargar tabla…</b> usa un CSV de dos columnas, y <b>Guardar tabla…</b> lo crea, para repetir lo mismo en otro archivo.",
      "<b>Aplicar</b> agrega la acción al campo. Para cambiarla después, <b>Editar</b> en su tarjeta.",
  )}
  <h3>Quitar o marcar filas repetidas o con valores atípicos</h3>
  {img("03f_filas", "80 filas repiten el número de venta. De cada par queda la primera.")}
  {leyenda(
      "<b>Filas:</b> acá se trabaja con filas enteras. <b>Valores</b> vuelve a las limpiezas de cada campo.",
      "<b>Son repetidas si coinciden en</b> toda la fila o en algunos campos, como un número de venta.",
      "<b>Dejar todas</b>, <b>Marcar</b> o <b>Dejar una:</b> la primera, la última o la de mayor valor en un campo, por ejemplo la fecha más reciente. Ese campo no tiene que estar entre los que coinciden: si está, las repetidas empatan y queda la primera.",
      "<b>Valores atípicos:</b> en qué campos numéricos buscarlos. Después elegís si esas filas se dejan, se marcan o se quitan.",
      "<b>Buscar</b> recorre todo el archivo y no quita nada.",
      "<b>Tarjetas:</b> cuántas filas hay, cuántas tienen atípicos, cuántas sobran y cuántas quedan.",
      "<b>Qué se encontró</b>, y si esas filas se dejan, se marcan o se quitan.",
      "<b>Filas</b> de lo elegido arriba, con cuál queda. Si tienen otro dato distinto, mirá bien cuál conviene.",
      "<b>Guardar las quitadas aparte…</b> las deja en otro archivo, para revisarlas.",
  )}
  <p><b>Marcar</b> no quita ninguna fila. Agrega al final de la salida una columna con verdadero o falso: <code>REPETIDA</code> es
  verdadera en las filas que sobran y falsa en la que quedaría, y <code>ATIPICO</code> es verdadera en las que tienen un valor atípico. Podés
  cambiar entre dejar, marcar y quitar sin volver a buscar.</p>
  <div class="nota">Solo se buscan atípicos en <b>campos numéricos</b>. Si un importe está guardado como texto, convertilo primero a número en
  <b>Valores</b>.</div>
  <div class="nota">Primero se aplica el filtro, después se quitan los atípicos y al final las repetidas. Las filas sin ningún dato en los campos
  elegidos no se toman como repetidas. Se comparan los valores <b>ya limpios</b>: si le quitaste los espacios a un campo, <i>Ana</i> y <i>Ana&nbsp;</i> son la misma. Para comparar los originales, destildá <b>Usar los valores limpios</b>.</div>
  <div class="nota aviso">Un valor atípico <b>no siempre es un error</b>: puede ser una venta enorme, pero real. Mirá las filas antes de quitarlas.</div>
  <h3>Revisar las sugerencias</h3>
  <p>Muestra, campo por campo, lo que la aplicación propone según una muestra, y cómo quedaría.</p>
  {img("03b_revision", "0.125 se puede leer como 125 o como 0,125: lo elegís vos.")}
  {leyenda(
      "<b>Campos</b> agrupados: los que hay que mirar, los que no tienen avisos y los que no tienen sugerencias.",
      "<b>Respuestas posibles</b>, con el resultado de cada una. Si el número se puede leer de dos maneras, no viene ninguna elegida.",
      "<b>Antes y después</b> de la respuesta elegida.",
      "<b>Agregar acción…</b> suma otra a la misma decisión.",
      "<b>Posponer</b> deja el campo como estaba y pasa al siguiente.",
      "<b>Aceptar y seguir</b> guarda la decisión de ese campo.",
      "<b>Aceptar los que no tienen avisos</b>, todos juntos. Los dudosos quedan para decidir uno por uno.",
  )}
  <p>Para usarla:</p>
  <ol>
    <li>Apretá <b>Revisar sugerencias…</b> El número entre paréntesis dice cuántos campos tienen algo para decidir.</li>
    <li>Empezá por <b>Para revisar</b>: son los que tienen un número dudoso o valores que no se pueden convertir.</li>
    <li>Elegí una respuesta, mirá el antes y el después, y apretá <b>Aceptar y seguir</b>.</li>
    <li>Con los dudosos resueltos, <b>Aceptar los que no tienen avisos</b> termina con el resto.</li>
  </ol>
  <p>Podés cerrar la ventana en cualquier momento: lo aceptado queda guardado, y lo demás, como estaba. Para corregir una decisión, volvé a
  elegir el campo en la lista o quitá la acción en la pantalla principal.</p>
  <p>También propone <b>no exportar</b> una columna que está vacía o que tiene un solo valor: no agrega información. Si decidís dejarla,
  no vuelve a proponerlo.</p>
  <h3>Importes y otros números</h3>
  <p>Fijate cómo están escritos en tu archivo, porque <code>1.234</code> puede ser mil doscientos treinta y cuatro o uno con
  decimales:</p>
  <table class="etiquetas">
    <tr><td><b>Con coma decimal</b></td><td><code>$ 1.234,56</code> pasa a ser 1234,56. Es lo habitual en Argentina.</td></tr>
    <tr><td><b>Con punto decimal</b></td><td><code>USD 1,234.56</code> pasa a ser 1234,56.</td></tr>
    <tr><td><b>Ambos</b></td><td>Para un campo con las dos formas mezcladas, como <code>19133,45</code> y <code>79405.46</code>: cada valor se
    lee con su separador. Lo que se puede leer de dos maneras, como <code>1.234</code>, queda vacío y se avisa.</td></tr>
    <tr><td><b>Se quita solo</b></td><td>$, AR$, U$S, US$, USD, ARS, €, EUR, £, R$, % y los separadores de miles. <code>15 %</code> pasa
    a ser 15.</td></tr>
    <tr><td><b>Negativos</b></td><td><code>-5</code>, <code>5-</code> y <code>(5)</code> son menos cinco.</td></tr>
    <tr><td><b>Fechas</b></td><td><code>31/12/2024</code>, <code>31-12-2024</code> o <code>2024-12-31</code>: siempre día, mes y año, con el
    año de cuatro cifras.</td></tr>
  </table>
  <div class="nota">Lo que no se puede convertir, como <code>a convenir</code> o un número de más de 15 cifras, <b>queda vacío</b>
  en la columna limpia. La aplicación nunca lo adivina, y al terminar avisa en qué campos pasó.</div>
  <div class="nota ok">La columna original <b>no se toca</b>: se agrega otra al lado, con el mismo nombre más
  <b>_LIMPIO</b> (en el ejemplo, <code>DESCRIPCION_LIMPIO</code>). Al quitar el HTML se conservan los párrafos.</div>
  <p>Las sugerencias salen de una muestra de los valores: mirá los ejemplos antes de convertir.</p>
</section>

<section id="paso3">
  <h2><span class="paso">Paso 3</span> Elegir dónde y cómo guardar</h2>
  <p>Todo se elige en la sección <b>Convertir</b>.</p>
  {img("04_opciones", "La sección Convertir, con el formato CSV elegido.")}
  {leyenda(
      "<b>Qué convertir:</b> tildá una, dos o las tres opciones. Cada una dice qué se exporta y cuántas filas tiene. "
      "Abajo se explican.",
      "<b>Formato:</b> Parquet, CSV, Excel o una base DuckDB. Mirá la tabla de abajo para decidir.",
      "<b>Separador</b> (solo CSV): el carácter que separa las columnas. <b>Punto y coma</b> es el que usa Excel "
      "en español.",
      "<b>Compresión</b> (solo CSV): <b>ZIP</b> guarda el CSV dentro de un <code>.zip</code>, que ocupa mucho "
      "menos. <i>Sin comprimir</i> deja un <code>.csv</code> común.",
      "<b>Comillas</b> (solo CSV): dejá <b>Texto y saltos (recomendado)</b>. Los textos van entre comillas, así que si "
      "uno contiene el separador (por ejemplo, un <code>;</code>), comillas o varios renglones, no se corre de "
      "columna ni se parte en varias filas.",
      "<b>Revisión del separador</b> (solo CSV): la aplicación busca el separador elegido dentro de los textos "
      "de los archivos marcados. Si no aparece, muestra una tilde verde. Si aparece, dice en qué columnas y "
      "ofrece otro con el botón <b>Usar</b>. En archivos grandes tarda un poco (en uno de 10 GB, cerca de un "
      "minuto y medio), pero podés seguir eligiendo opciones mientras tanto.",
      "<b>Carpeta de salida:</b> escribila o usá <b>Elegir…</b> para buscarla.",
      "<b>Misma carpeta</b> borra la carpeta elegida: así, cada archivo convertido se guarda junto a su <code>.qvd</code>.",
      "<b>Omitir si la salida ya existe:</b> si ya hay un archivo convertido con el mismo nombre, lo deja como "
      "está y no lo vuelve a generar.",
      "<b>Verificar integridad contra QVD:</b> compara el resultado con el original. Dejala siempre tildada. "
      "Normalmente revisa una muestra de filas; con <b>Verificar todas las filas</b> compara el archivo entero, y tarda más.",
      "<b>Salida estimada</b> y espacio libre en el disco. Es una aproximación, con una diferencia de alrededor del "
      "25 %. Si el resultado puede no entrar, la aplicación pregunta antes de convertir.",
      "<b>Qué se va a escribir:</b> cada archivo que se va a generar, con sus filas y columnas. <b>Qué va a pasar</b> avisa si es "
      "nuevo o si ya existe uno con ese nombre.",
  )}
  <h3>Qué se puede convertir</h3>
  <ul>
    <li><b>Archivos procesados:</b> los marcados en la lista, con los campos, nombres, filtros y limpiezas de <b>Preparar
    salida</b>.</li>
    <li><b>Consulta:</b> el resultado completo de la última consulta que ejecutaste en <b>Consultar</b>.</li>
    <li><b>Archivos originales:</b> los mismos marcados, pero sin ningún cambio: con todas las filas y los campos, sin
    filtros ni limpiezas. Si los
    convertís junto con los procesados, llevan <code>_original</code> en el nombre. Un archivo al que no le hiciste ningún
    cambio sale una sola vez, sin ese agregado.</li>
  </ul>
  <p>Si hay un filtro o una consulta larga, la cantidad de filas puede tardar un poco en aparecer. Podés convertir sin
  esperarla.</p>
  <h3>¿Parquet, CSV, Excel o DuckDB?</h3>
  <table class="comparar">
    <thead><tr><th></th><th>Parquet</th><th>CSV</th><th>Excel</th><th>DuckDB</th></tr></thead>
    <tbody>
      <tr><th>Conviene para</th><td>Power BI, Python, R y otras herramientas de análisis</td>
          <td>Sistemas que piden un archivo de texto. También se abre en Excel</td>
          <td>Trabajar en Excel: se abre con doble clic, listo para filtrar y ordenar</td>
          <td>Consultar varias tablas con SQL desde DuckDB, DBeaver o Python</td></tr>
      <tr><th>Tamaño</th><td>Más chico: suele ocupar bastante menos que el QVD</td>
          <td>Más grande, salvo que lo comprimas en ZIP</td>
          <td>Parecido al del QVD</td>
          <td>Intermedio: suele ocupar más que Parquet</td></tr>
      <tr><th>Fechas y números</th><td>Se conservan como fechas y números</td>
          <td>Todo queda como texto; el programa que lo abre los interpreta</td>
          <td>Se conservan como fechas y números</td>
          <td>Se conservan como fechas y números</td></tr>
      <tr><th>Archivos grandes</th><td>Sin problema</td>
          <td>Sin problema, pero Excel no abre más de 1.048.576 filas</td>
          <td>Hasta 1.048.575 filas. Con más de 500.000 tarda en abrirse</td>
          <td>Sin problema</td></tr>
      <tr><th>Qué se genera</th><td>Un archivo por cada elemento</td><td>Un archivo por cada elemento</td><td>Un libro por cada elemento</td>
          <td>Una sola base, con una tabla por cada elemento</td></tr>
    </tbody>
  </table>
  <p><b>Si no estás seguro, elegí Parquet.</b> Elegí Excel cuando lo vayas a abrir ahí, y CSV cuando te lo pidan
  así.</p>
  <h3>Guardar en Excel</h3>
  {img("32_excel", "La sección Convertir, con el formato Excel elegido.")}
  {leyenda(
      "<b>Formato:</b> elegí <b>Excel (.xlsx)</b>.",
      "Un recordatorio de lo que entra en un libro.",
      "<b>Qué va a pasar</b> avisa si un archivo no entra en Excel. Ese no se convierte; los demás, sí.",
      "<b>Convertir a Excel</b> crea los libros.",
  )}
  <ul>
    <li>Cada libro tiene una hoja, <b>Datos</b>, con los títulos fijos y los botones para filtrar.</li>
    <li><b>Si hay más de 1.048.575 filas,</b> no entran en una hoja. Filtralas en <b>Preparar salida</b>, o elegí Parquet o CSV.</li>
    <li><b>Los números de más de 15 cifras</b> van como texto, porque Excel les cambiaría las últimas. También las fechas
    anteriores a marzo de 1900, que Excel no admite. <b>Resultados</b> dice en qué campos pasó y cuántas veces.</li>
    <li><b>Un texto de más de 32.767 caracteres</b> no entra en una celda: el archivo no se convierte y se avisa en qué campo está.</li>
    <li>Un texto como <code>=1+1</code> se ve tal cual: Excel no lo ejecuta.</li>
    <li>Cerrá el libro en Excel antes de volver a convertirlo.</li>
  </ul>
  <h3>Guardar todo en una base DuckDB</h3>
  <p>Con el formato <b>Base DuckDB</b>, todo lo que tildaste queda junto en un único archivo <code>.duckdb</code>:</p>
  {img("27_duckdb", "Dos archivos y una consulta, que van a quedar como tres tablas de la misma base.")}
  {leyenda(
      "<b>Qué convertir:</b> acá van los archivos procesados y la consulta.",
      "<b>Formato:</b> elegí <b>Base DuckDB</b>.",
      "<b>Nombre de la base.</b> Si ya existe, se pregunta antes de reemplazarla entera.",
      "Cada renglón es una <b>tabla</b>. El nombre sale del archivo; es el mismo que se usa en <b>Consultar</b>. El "
      "resultado de la consulta queda en la tabla <code>RESULTADO</code>.",
      "<b>Convertir a DuckDB</b> arma la base.",
  )}
  <ul>
    <li>Si algo falla o cancelás, <b>la base no se guarda</b> y la anterior queda como estaba. En <b>Resultados</b> se
    ve cuál falló.</li>
    <li>Cerrá la base en los otros programas antes de reemplazarla. Si está abierta, la aplicación avisa.</li>
    <li>Mientras se arma, hace falta lugar en el disco para los datos dos veces. El tamaño final se sabe al terminar.</li>
    <li>DuckDB no distingue mayúsculas: si un archivo tiene los campos <code>Nombre</code> y <code>NOMBRE</code>, uno queda
    como <code>NOMBRE_2</code>.</li>
    <li>Una <a href="#recetas">receta</a> también puede armar la base, incluso de forma programada.</li>
  </ul>
  <h3>Otras opciones</h3>
  <ul>
    <li><b>Compresión</b> (solo Parquet): dejá <code>zstd</code>, que comprime bien y es rápida.</li>
    <li><b>Describir cada campo:</b> calcula la descripción de cada columna que se ve en Resultados. Si la
    destildás, la conversión de archivos muy grandes termina antes, pero esa descripción queda incompleta.</li>
    <li><b>Convertir solo si cambió:</b> omite los archivos que siguen iguales desde la última conversión con las mismas
    opciones. Sirve cuando convertís la misma carpeta seguido.</li>
    <li><b>Guardar constancia:</b> deja junto a la salida un archivo terminado en <code>.constancia.json</code>, que dice
    qué archivo se convirtió, cuándo, cuántas filas salieron, con qué filtros y qué se verificó. Incluye la huella
    SHA-256 de los dos archivos: si alguno se modifica, la huella cambia. Se abre con el Bloc de notas.</li>
    <li><b>Incluir valores de los datos en ellos:</b> la constancia y el informe técnico dicen qué campos se filtraron, pero
    no con qué valores, para que se puedan compartir. Tildá esta opción si los necesitás adentro.</li>
    <li><b>Compresión</b> (solo Parquet): dejá <b>zstd</b>. Con <b>gzip</b> tarda unas cuatro veces más y ocupa casi lo mismo:
    usala solo si te la piden.</li>
    <li><b>Un solo campo en CSV:</b> cada valor vacío (nulo) queda como una línea en blanco, y algunos programas la saltean. La
    aplicación lo avisa. Para evitarlo, agregá otro campo o elegí Parquet o Excel.</li>
    <li><b>Decimales con coma</b> (solo CSV): escribe <code>1234,5</code> en lugar de <code>1234.5</code>, como lo espera Excel
    en español. Usala con un separador que no sea la coma.</li>
    <li><b>Proteger fórmulas</b> (solo CSV): agrega un apóstrofo a los textos que empiezan con <code>=</code>, <code>+</code>,
    <code>-</code> o <code>@</code>, para que Excel no los ejecute. Cambia esos textos: usala solo si el archivo se abre en Excel.</li>
    <li><b>Guardar informe técnico (JSON):</b> deja junto a cada archivo convertido un informe técnico. Solo hace falta si
    alguien de sistemas te lo pide.</li>
  </ul>
  <div class="nota">La aplicación <b>recuerda</b> la carpeta, el formato y sus opciones para la próxima vez que la
  abras. Las casillas no se recuerdan: la verificación siempre arranca tildada.</div>
</section>

<section id="paso4">
  <h2><span class="paso">Paso 4</span> Convertir</h2>
  <p>Tocá <b>Convertir a Parquet</b> (o a CSV, o a DuckDB), abajo a la derecha. Mientras trabaja, la ventana sigue respondiendo y
  muestra el avance:</p>
  {img("05_progreso", "Un archivo grande a mitad de camino.")}
  {leyenda(
      "Qué archivo se está procesando y en qué etapa está.",
      "<b>Barra de progreso</b> de todo el lote.",
      "Tiempo transcurrido, cuánto falta aproximadamente y velocidad.",
      "<b>Cancelar</b> detiene el proceso. Lo que se estaba generando se descarta: nunca queda un archivo a medias, "
      "y si había una versión anterior, sigue intacta.",
  )}
  <p>Mientras se convierte, las opciones quedan bloqueadas, para que nada cambie a mitad de camino.</p>
  <h3>Si el separador aparece en los datos</h3>
  <p>Si elegiste CSV y el separador aparece dentro de algún texto, antes de empezar aparece esta pregunta:</p>
  {img("11_separador", "Pregunta antes de convertir con un separador que aparece en los datos.", "520px")}
  <ul>
    <li><b>Usar</b> (con el separador sugerido): cambia el separador y convierte.</li>
    <li><b>Convertir igual:</b> mantiene el separador elegido. Excel y Power BI lo leen bien igual, gracias a las comillas.</li>
    <li><b>Cancelar:</b> no hace nada y vuelve a la pantalla anterior.</li>
  </ul>
  <h3>Si el archivo ya existe</h3>
  <p>Si en la carpeta de salida ya hay archivos con el mismo nombre, antes de empezar aparece esta pregunta:</p>
  {img("09_reemplazar", "Pregunta antes de reemplazar archivos existentes.", "320px")}
  <ul>
    <li><b>Omitir existentes:</b> convierte solo los que no existen. Es la opción segura.</li>
    <li><b>Reemplazar:</b> genera todo de nuevo y pisa los archivos anteriores.</li>
    <li><b>Cancelar:</b> no hace nada y vuelve a la pantalla anterior.</li>
  </ul>
  <div class="nota">¿Dos archivos con el mismo nombre que vienen de carpetas distintas? No se pisan entre sí: al
  nombre del resultado se le agrega el de la carpeta de origen, por ejemplo <code>VENTAS__2024.parquet</code>.</div>
  <h3>Solo inspeccionar</h3>
  <p>El botón <b>Solo inspeccionar</b> analiza los archivos y muestra la descripción de sus columnas, pero
  <b>no guarda nada</b>. Sirve para conocer un archivo antes de convertirlo.</p>
</section>

<section id="paso5">
  <h2><span class="paso">Paso 5</span> Revisar los resultados</h2>
  <p>Al terminar, la aplicación pasa sola a la sección <b>Resultados</b>.</p>
  {img("06_resumen", "Resultado de un lote de tres archivos: dos salieron bien y uno tenía un problema.")}
  {leyenda(
      "<b>Estado general</b> del último proceso. Abajo, en esta guía, se explica qué significa cada uno.",
      "<b>Archivo:</b> elegí de cuál querés ver el detalle. También podés elegirlo en la lista de la izquierda.",
      "<b>Indicadores</b> del archivo elegido: filas, tamaño, verificación, tiempo y columnas limpiadas.",
      "<b>Resumen del lote:</b> una fila por cada elemento convertido, con su estado y su filtro, si tiene. Aparece cuando convertís más de uno. Un clic "
      "en una fila muestra ese archivo; doble clic abre sus columnas.",
      "<b>Resumen</b> del proceso, y abajo, la carpeta donde quedó guardado.",
      "<b>Volver a Convertir:</b> regresa a <b>Convertir</b>, con los mismos archivos, por ejemplo para "
      "convertirlos a otro formato.",
      "<b>Nuevo lote:</b> vacía la lista para empezar con otros archivos. Si preparaste algo, pregunta antes. Conserva la carpeta y "
      "el formato elegidos.",
  )}

  <h3>El resultado de una consulta</h3>
  <p>Al elegirlo, se ve con qué consulta y con qué filtros se obtuvo:</p>
  {img("28_consulta_resultado", "El resultado de una consulta, con su SQL desplegado.")}
  {leyenda(
      "<b>Ver consulta</b> muestra el SQL y lo vuelve a ocultar. Podés seleccionarlo y copiarlo.",
      "<b>Filtro</b> de cada tabla que usó la consulta. También dice si no tenía, o si se usaron los originales completos.",
      "La <b>consulta</b> tal como se ejecutó.",
      "En el <b>Resumen del lote</b>, la columna <b>Filtro</b> lo dice para cada elemento. Si no entra, dejá el mouse encima "
      "para leerlo completo.",
  )}
  <p>Figura <i>No aplica</i> porque no hay un QVD contra el cual comparar una consulta.</p>

  <h3>El detalle de cada columna</h3>
  <p>En la pestaña <b>Tabla de campos</b> está la descripción de cada columna del archivo elegido:</p>
  {img("07_campos", "Indicadores y tabla de campos de un archivo convertido.")}
  {leyenda(
      "<b>Tamaño salida:</b> cuánto ocupa el archivo nuevo y cuánto se redujo respecto del original.",
      "<b>Verificación:</b> <i>Correcta</i> significa que la copia coincide con el original. Debajo dice cuántas "
      "filas se compararon, y el título, si fue una <b>muestra</b> o <b>todas las filas</b>.",
      "<b>Campos limpiados:</b> cuántas columnas limpias se agregaron.",
      "<b>Filtro:</b> escribí parte de un nombre o de un tipo para encontrar columnas rápido.",
      "<b>Tipo en la salida:</b> cómo quedó guardada cada columna en el archivo nuevo.",
      "<b>Tipo sugerido:</b> el tipo que mejor le quedaría según sus datos. Es solo una recomendación; no cambia "
      "el archivo.",
      "<b>Detalle:</b> información útil, como el rango de valores, el largo de los textos o los valores posibles.",
      "<b>Abrir carpeta:</b> abre en el Explorador la carpeta donde quedó el archivo, con el archivo ya seleccionado.",
      "<b>Guardar campos…</b> guarda esta tabla de columnas en un archivo CSV, por ejemplo para documentar los datos.",
  )}
  <p>Las etiquetas de colores ayudan a reconocer el tipo de dato de un vistazo. Son las mismas en toda la aplicación. Si pasás el mouse por encima,
  aparece una explicación:</p>
  <table class="etiquetas">
    <tr><td><span class="chip">123</span></td><td>Números: enteros o con decimales.</td></tr>
    <tr><td><span class="chip">ABC</span></td><td>Texto.</td></tr>
    <tr><td><span class="chip"><svg width="16" height="14" viewBox="0 0 16 14" fill="none" stroke="#fff" stroke-width="1.5" stroke-linecap="round"><rect x="2.5" y="3" width="11" height="9.5" rx="1"/><path d="M2.5 6h11M5.5 1.5v2.5M10.5 1.5v2.5"/></svg></span></td><td>Fechas.</td></tr>
    <tr><td><span class="chip"><svg width="16" height="14" viewBox="0 0 16 14" fill="none" stroke="#fff" stroke-width="1.5" stroke-linecap="round"><circle cx="8" cy="7" r="5.5"/><path d="M8 4v3l2.2 1.3"/></svg></span></td><td>Fechas con hora.</td></tr>
    <tr><td><span class="chip"><svg width="16" height="14" viewBox="0 0 16 14" fill="none" stroke="#fff" stroke-width="1.5" stroke-linecap="round"><path d="M3.5 7.5l3 3 6-7"/></svg></span></td><td>Sí o no: columnas con solo dos valores posibles, como 0 y 1.</td></tr>
  </table>

  <h3>Si algo salió mal</h3>
  <p>Cuando un archivo tiene un problema, al elegirlo aparece un mensaje que explica qué pasó y qué hacer:</p>
  {img("08_error", "Mensaje para un archivo dañado.")}
  {leyenda(
      "Explicación del problema, en palabras simples.",
      "<b>Registro de ejecución:</b> muestra en qué paso falló. Si pedís ayuda a sistemas, usá <b>Copiar detalle técnico</b> y mandales ese texto.",
  )}
  <p>Un archivo con error no frena a los demás: el resto del lote se convierte igual.</p>
  <h3>El registro de ejecución</h3>
  <p>La pestaña <b>Registro de ejecución</b> muestra, paso a paso, todo lo que hizo la aplicación desde que la
  abriste. También se puede mirar mientras convierte.</p>
  {img("15_registro", "Pasos y tiempos de cada tarea; lo más reciente, arriba.")}
  {leyenda(
      "<b>Registro de ejecución:</b> nunca es obligatorio mirarlo; sirve para saber cuánto tardó cada paso o qué falló.",
      "Cada paso lleva una marca: <b>✓</b> terminó bien, <b>●</b> está en curso y <b>×</b> falló. Los errores "
      "aparecen en rojo, con el motivo.",
      "<b>Copiar</b> copia el texto que ves.",
      "<b>Copiar detalle técnico</b> agrega los mensajes internos: es lo que conviene mandar a sistemas.",
      "<b>Ocultar valores:</b> viene tildada. Quita los datos de lo que copiás o guardás: ejemplos, rangos, filtros "
      "y diferencias. Los nombres de archivos, carpetas y campos se mantienen.",
      "<b>Guardar…</b> lo deja en un archivo de texto. El registro se pierde al cerrar la aplicación, así que "
      "guardalo si lo necesitás después.",
  )}
</section>

<section id="consultar">
  <h2>Consultar los archivos <span class="opcional">opcional</span></h2>
  <p>La sección <b>Consultar</b> responde preguntas sobre los archivos de la lista <b>sin convertirlos</b>: cuántas filas
  hay por categoría, qué valores se repiten o qué datos coinciden entre dos archivos. Las consultas se escriben en
  <b>SQL</b>, pero no hace falta saberlo para empezar: <b>Ejemplos</b> las escribe por vos.</p>
  {img("20_consultar", "Productos por categoría, cruzando dos archivos.")}
  {leyenda(
      "Cada archivo es una <b>tabla</b>. El ícono de cada campo indica su tipo de dato, y a la derecha se marca si "
      "puede ser una clave. Con doble clic en una tabla o un campo, su nombre se agrega a la consulta. También podés seleccionar "
      "varios campos, con <b>Ctrl</b> o <b>Mayús</b>, y arrastrarlos: se agregan separados por comas.",
      "<b>Con filtros de filas:</b> si un archivo tiene un filtro en <b>Preparar salida</b>, la consulta usa solo las filas "
      "que cumplen. Esa tabla tiene el ícono en naranja, y sus campos filtrados, tres rayas: al pasar el mouse se ve la "
      "condición. Elegí <b>Originales completos</b> para usar todas.",
      "En <b>Ejemplos</b> elegí qué querés averiguar. Después podés cambiar el texto. Si la consulta tiene un error, se marca "
      "dónde está y, cuando se sabe cómo arreglarlo, aparece <b>Corregir</b>.",
      "Apretá <b>Ejecutar</b>, o <b>Ctrl+Enter</b>.",
      "Acá se ve cuántas filas tiene el resultado y cuánto tardó, o qué hay que corregir.",
      "Se muestran las primeras 1.000 filas, numeradas. El ícono de cada columna indica su tipo de dato: <b>ABC</b> es "
      "texto, <b>123</b> es número, el calendario es fecha y el reloj, fecha y hora. Con un clic en el encabezado, "
      "las filas que se ven se ordenan de mayor a menor; con otro, al revés, y con el tercero vuelven a su orden. Para "
      "ordenar el resultado completo, usá <code>ORDER BY</code> en la consulta.",
      "<b>Elegir formato y guardar…</b> lleva a <b>Convertir</b>, para guardar el resultado completo con el formato, el nombre y la "
      "carpeta que elijas.",
      "La flecha <b>oculta la lista de tablas</b>, para ver mejor la consulta. Con otro clic vuelve.",
  )}
  <h3>Guardar el resultado de una consulta</h3>
  <p>Primero ejecutala y después apretá <b>Elegir formato y guardar…</b> Se guardan todas las filas, no solo las primeras 1.000.
  También podés tildar <b>Consulta</b> en <b>Convertir</b>, sola o junto con los archivos.
  Si cambiás la consulta, un filtro o la lista de archivos, hay que <b>ejecutarla de nuevo</b>: la aplicación te lo avisa.</p>
  <div class="nota">Si la consulta usa valores al azar, la hora actual o <code>LIMIT</code>, se guarda el mismo resultado que
  viste. Para eso, la aplicación reserva todas las filas al ejecutarla: si son muchas, tarda un poco más.</div>
  <h3>Qué significan PK y FK</h3>
  <ul>
    <li><b>PK</b> (clave primaria): cada fila parece tener un valor distinto en ese campo, como un número de cliente en el
    archivo de clientes.</li>
    <li><b>FK</b> (clave foránea): el campo se llama igual que la posible PK de otro archivo, así que sirve para cruzarlos.</li>
  </ul>
  <p>Son <b>sugerencias</b>: la aplicación las deduce de los nombres y de la cantidad de valores distintos, porque el QVD
  no guarda las claves. No detecta claves formadas por varios campos ni campos relacionados con nombres diferentes. Al dejar
  el mouse sobre un campo se ve el detalle.</p>
  <h3>Qué hace cada ejemplo</h3>
  <ul>
    <li><b>Ver las primeras filas:</b> muestra 100 filas de un archivo.</li>
    <li><b>Contar por campo:</b> dice cuántas filas hay de cada valor.</li>
    <li><b>Buscar duplicados:</b> muestra los valores que aparecen en más de una fila.</li>
    <li><b>Cruzar dos archivos por:</b> junta las filas que tienen el mismo valor en un campo. Primero aparecen los campos que
    parecen no repetirse en uno de los archivos: suelen ser los correctos.</li>
    <li><b>Unir archivos con los mismos campos:</b> pone uno a continuación del otro, por ejemplo ventas de dos años. La
    columna <b>ORIGEN</b> dice de qué archivo salió cada fila.</li>
    <li><b>Convertir tipos:</b> un texto en número o en fecha.</li>
    <li><b>Comparar cada fila con las demás:</b> numerarlas, quedarse con la última de cada grupo, calcular qué parte del total
    es cada una o ir acumulando.</li>
  </ul>
  <div class="nota">Si el campo del cruce <b>se repite en los dos archivos</b>, cada fila de uno se combina con todas las que
  coinciden en el otro, y los totales salen más grandes de lo real. El menú lo avisa.</div>
  <h3>Lo que conviene saber</h3>
  <ul>
    <li>Las consultas respetan los <b>filtros</b> de <b>Preparar salida</b>, y el resultado dice cuáles se aplicaron. Los
    campos, los nombres y las limpiezas que elegiste ahí no cambian las consultas.</li>
    <li>Una consulta <b>no modifica</b> los archivos y solo puede leer los de la lista.</li>
    <li>Si un campo guarda un número y un texto, aparece dos veces: con su nombre está el texto, y terminado en
    <b>_NUMERO</b>, el número, que es el que sirve para sumar.</li>
    <li>El CSV sale con el separador y las comillas elegidos en <b>Convertir</b>.</li>
    <li>El texto de la consulta se pierde al cerrar la aplicación. Para conservarlo, usá <b>Archivo → Guardar consulta…</b></li>
    <li>Pedí solo los campos que necesites: con archivos de varios GB, <code>SELECT *</code> tarda mucho más.</li>
  </ul>
</section>

<section id="calidad">
  <h2>Controlar la calidad de los datos <span class="opcional">opcional</span></h2>
  <p>En <b>Explorar → Calidad</b> se escribe qué tiene que cumplir cada campo, y la aplicación cuenta las filas que no lo
  cumplen. Después podés marcarlas o quitarlas de la salida. El QVD no cambia.</p>
  {img("23_calidad", "Reglas comprobadas sobre un archivo de productos.")}
  {leyenda(
      "<b>Calidad</b> abre las reglas del archivo seleccionado.",
      "<b>Tarjetas:</b> cuántas reglas hay en cada estado. Al elegir una, la tabla muestra solo esas.",
      "<b>+ Regla</b> agrega una: elegí el campo, qué tiene que cumplir y el valor.",
      "<b>Sugerir…</b> propone algunas según los datos, para que elijas cuáles agregar. Que hoy se cumplan no significa que "
      "siempre tengan que cumplirse.",
      "<b>Comprobar</b> revisa todas las filas del archivo, aunque haya un filtro.",
      "<b>Reglas:</b> estado, filas que no cumplen y porcentaje. La elegida se edita al costado.",
      "<b>Si no se cumple:</b> elegí si es un error o un aviso.",
      "<b>Filas que no cumplen, en la salida:</b> <b>Dejar</b>, <b>Marcar</b> o <b>Quitar</b>. Está explicado más abajo.",
      "<b>Filas que no cumplen</b> la regla elegida, con el motivo. El botón abre hasta 1.000.",
      "<b>Guardar informe…</b> guarda todo en una página HTML. Tildá <b>Incluir valores de ejemplo</b> solo si podés mostrar datos.",
  )}
  <h3>¿Error o aviso?</h3>
  <table class="etiquetas">
    <tr><td><b>Error</b></td><td>El dato no debería existir. Por ejemplo, un número de cliente repetido o una edad
    negativa.</td></tr>
    <tr><td><b>Aviso</b></td><td>Conviene revisarlo, pero puede ser correcto. Por ejemplo, un importe negativo, que puede ser
    una devolución.</td></tr>
  </table>
  <h3>Marcar o quitar las filas con error</h3>
  <table class="etiquetas">
    <tr><td><b>Dejar</b></td><td>Salen igual que las demás. Es lo que pasa si no elegís nada.</td></tr>
    <tr><td><b>Marcar</b></td><td>Salen todas, y se agrega una columna de verdadero o falso con el nombre del campo, como
    <code>CUIT_ERROR</code>: es verdadera en las que no cumplen. Si un campo tiene varias reglas que marcan, comparten la columna.</td></tr>
    <tr><td><b>Quitar</b></td><td>No van a la salida. En <b>Limpieza → Filas</b>, <b>Guardar las quitadas aparte…</b> las deja en otro archivo.</td></tr>
  </table>
  <p>Son las mismas filas que cuenta <b>Comprobar</b>: se miran los valores originales, antes de las limpiezas.</p>
  <h3>Comprobar un CUIT o CUIL</h3>
  <p>La regla <b>es un CUIT o CUIL válido</b> mira que tenga 11 dígitos y que el último, el verificador, corresponda a los demás. Se
  tienen en cuenta solo los números: da igual si está escrito con guiones, con una barra, con puntos o todo junto. Cada fila que no cumple
  dice por qué.</p>
  <table class="etiquetas">
    <tr><td><b>30-12345678-9</b></td><td>El dígito verificador es 9, y tendría que ser 1.</td></tr>
    <tr><td><b>30-1234567/1</b></td><td>Tiene 10 dígitos, y tienen que ser 11.</td></tr>
  </table>
  <p>Hay otras dos formas de usarlo, en <b>Preparar salida</b>. En <b>Filtrar</b>, las condiciones <b>es un CUIT o CUIL válido</b> y <b>no es
  un CUIT o CUIL válido</b> eligen qué filas salen. En <b>Limpieza</b>, la acción <b>Vaciar lo que no es un CUIT</b> deja la fila y borra solo ese
  dato en la copia limpia.</p>
  <div class="nota">Que el número esté bien formado no significa que esa persona o empresa exista. <b>Sugerir…</b> propone la regla si el campo
  parece tener CUIT, por su nombre o por sus valores.</div>
  <h3>Comprobar un e-mail</h3>
  <p>La regla <b>es un e-mail bien escrito</b> mira que tenga la forma <code>nombre@dominio.com</code>. Cada fila que no cumple dice por
  qué. También está en <b>Filtrar</b> y, en <b>Limpieza</b>, como <b>Vaciar los e-mail mal escritos</b>.</p>
  <table class="etiquetas">
    <tr><td><b>ana.ejemplo.com</b></td><td>No tiene @.</td></tr>
    <tr><td><b>ana@ejemplo</b></td><td>Después de la @ falta la terminación, como .com.</td></tr>
    <tr><td><b>ana@ejemplo.com; luis@ejemplo.com</b></td><td>Tiene más de una @: hay dos direcciones en el mismo campo.</td></tr>
  </table>
  <div class="nota">No dice si la casilla existe: para saberlo habría que mandar un correo.</div>
  <h3>Lo que conviene saber</h3>
  <ul>
    <li>Las filas <b>vacías</b> solo cuentan en la regla <b>no está vacío</b>. Un texto con solo espacios se considera
    vacío.</li>
    <li>En las fechas podés escribir <b>hoy</b>, o elegir <b>Siempre «hoy»</b> en el calendario: es la fecha en que se comprueba.</li>
    <li>Las reglas se guardan en la <a href="#recetas">receta</a>, y así se repiten sobre el archivo del mes siguiente. Una
    receta con reglas se abre con la versión 1.1.0 o una posterior.</li>
    <li>También se pueden comprobar sin abrir la aplicación, con <code>ConversorQVD-consola.exe</code> y la opción
    <code>--quality</code>. Está explicado en el <a href="https://github.com/mauroac78/ConversorQVD#control-de-calidad">README</a>.</li>
  </ul>
</section>

<section id="comparar">
  <h2>Comparar dos versiones de un archivo <span class="opcional">opcional</span></h2>
  <p><b>Explorar → Comparar</b> dice qué cambió entre dos QVD, por ejemplo el del mes pasado y el de este mes: qué filas son
  nuevas, cuáles ya no están y qué valores son distintos. No modifica ninguno de los dos.</p>
  {img("31_comparar", "Ventas de ejemplo de dos meses seguidos.")}
  {leyenda(
      "<b>Comparar</b> necesita que los dos archivos estén en la lista.",
      "<b>Versiones:</b> el archivo como estaba antes y como está ahora. Propone el más parecido al que tenés elegido.",
      "<b>Clave:</b> el campo que identifica a cada fila, como un número de venta. Si uno solo no alcanza, tildá varios.",
      "<b>Qué comparar:</b> destildá los campos que no te interesan, como una fecha de proceso.",
      "<b>Comparar</b> revisa todas las filas. Se puede cancelar.",
      "<b>Tarjetas:</b> cuántas filas son nuevas, se eliminaron, cambiaron o siguen iguales. Un clic muestra cuáles.",
      "<b>Antes y después</b> de cada valor que cambió. Se ven hasta 1.000; al exportar van todos.",
      "<b>Campos que cambiaron:</b> un clic deja solo los cambios de ese campo, y otro clic muestra todos.",
      "<b>Exportar diferencias…</b> las guarda en CSV, Excel o Parquet.",
  )}
  <h3>Lo que conviene saber</h3>
  <ul>
    <li><b>La clave no se puede repetir.</b> Si se repite, no habría forma de saber qué fila corresponde a cuál: la aplicación
    lo avisa, con un ejemplo, y pide agregar otro campo.</li>
    <li>Se comparan los archivos <b>originales completos</b>: los filtros y las limpiezas de <b>Preparar salida</b> no cuentan.</li>
    <li>Si un campo cambió de tipo, se avisa y se comparan los valores: el número 5,5 y el texto <code>5.5</code> son iguales.</li>
    <li>Si un campo guarda un número y un texto, se compara el texto, que es lo que se ve.</li>
    <li>Los campos que están en una sola versión aparecen en <b>Estructura</b> y no se comparan.</li>
  </ul>
  <h3>Dos maneras de exportar</h3>
  <table class="etiquetas">
    <tr><td><b>Un renglón por cambio</b></td><td>Clave, campo, antes y después. De las filas nuevas y eliminadas va solo la clave.</td></tr>
    <tr><td><b>Un renglón por fila</b></td><td>Cada campo en dos columnas, terminadas en <code>_ANTES</code> y
    <code>_DESPUES</code>, también en las filas nuevas y eliminadas.</td></tr>
  </table>
</section>

<section id="recetas">
  <h2>Repetir una conversión con recetas <span class="opcional">opcional</span></h2>
  <p>Una <b>receta</b> guarda toda la configuración: los archivos incluidos, sus campos, nombres y filtros, las
  limpiezas y las opciones de salida. No guarda los datos.</p>
  {img("19_recetas", "El menú Recetas.", "420px")}
  <ul>
    <li><b>Guardar como receta…</b> crea un archivo terminado en <code>.receta.json</code>. Podés compartirlo con otra
    persona, si las dos ven los archivos en la misma carpeta.</li>
    <li><b>Abrir receta…</b> carga los archivos y deja todo como estaba al guardarla.</li>
    <li><b>Copiar campos y filtro a los demás archivos…</b> repite la selección del archivo elegido en el resto de la
    lista. No necesita una receta.</li>
  </ul>
  <div class="nota ok">Si a un archivo le falta un campo que la receta necesita, la aplicación <b>lo avisa y no lo
  convierte</b>, en lugar de generar un resultado incompleto.</div>
  <h3>Programarla para que se ejecute sola</h3>
  <p>Con el <b>Programador de tareas</b> de Windows, la receta se puede ejecutar todos los días sin abrir la aplicación:</p>
  <ol>
    <li>Guardá la receta con una carpeta de salida elegida. Conviene tildar antes <b>Convertir solo si cambió</b>.</li>
    <li>En el menú <b>Recetas</b>, elegí <b>Copiar comando para programarla</b>.</li>
    <li>Abrí el <b>Programador de tareas</b> desde el menú Inicio y elegí <b>Crear tarea básica…</b></li>
    <li>Ponele un nombre y elegí cada cuánto se ejecuta.</li>
    <li>En <b>Acción</b>, elegí <b>Iniciar un programa</b>. Pegá el comando en <b>Programa o script</b> y apretá
    <b>Siguiente</b>. Si Windows pregunta si querés usar el resto como argumentos, respondé que sí.</li>
    <li>Terminá el asistente. Para probarla, hacé clic derecho en la tarea y elegí <b>Ejecutar</b>.</li>
  </ol>
  <p>Cada ejecución queda anotada en un archivo <code>.log</code>, junto a la receta. En el Programador, <b>Último resultado
  de la ejecución</b> dice cómo salió:</p>
  <table class="etiquetas">
    <tr><td><b>0x0</b></td><td>Todo salió bien, o no había cambios.</td></tr>
    <tr><td><b>0x1</b></td><td>Algún archivo falló, falta o le falta un campo. El <code>.log</code> dice cuál.</td></tr>
    <tr><td><b>0x2</b></td><td>No pudo empezar: por ejemplo, la receta no existe.</td></tr>
  </table>
  <div class="nota">Si movés la carpeta del programa o la receta, hay que copiar el comando de nuevo. La receta y la constancia
  guardan los valores de los filtros, y la receta, además, las carpetas: tenelo en cuenta antes de compartirlas.</div>
</section>

<section id="estados">
  <h2>Qué significa cada estado</h2>
  <p>Abajo a la izquierda de la ventana siempre se ve en qué estado está la aplicación:</p>
  <table class="estados">
    <tr><td><span class="est">Preparado</span></td><td>Lista para empezar. Abajo se indica cuántos archivos se van a
      convertir.</td></tr>
    <tr><td><span class="est">Procesando</span></td><td>Convirtiendo, inspeccionando o buscando HTML.</td></tr>
    <tr><td><span class="est">Verificando</span></td><td>Comparando el resultado con el original.</td></tr>
    <tr><td><span class="est ok">Completado</span></td><td>Todo terminó bien.</td></tr>
    <tr><td><span class="est aviso">Con avisos</span></td><td>Se convirtió, pero algo no se pudo hacer, por ejemplo
      aplicar una limpieza que no sirve para el tipo de la columna, o un campo tenía número y texto y se exportó el texto (se puede cambiar con <b>Cambiar campo…</b>). Elegí el archivo en Resultados para ver el aviso.</td></tr>
    <tr><td><span class="est error">Con errores</span></td><td>Al menos un archivo no se pudo convertir, o quedó con
      diferencias. Revisá el Resumen del lote.</td></tr>
    <tr><td><span class="est">Cancelado</span></td><td>Lo detuviste antes de terminar. No quedó ningún archivo a
      medias.</td></tr>
  </table>
  <p>En el <b>Resumen del lote</b>, cada archivo puede aparecer como <i>Convertido</i>, <i>Convertido con avisos</i>,
  <i>Inspeccionado</i>, <i>Omitido</i> (ya existía y no se tocó), <i>Sin cambios</i> (el original sigue igual y la salida es la vigente), <i>Con diferencias</i> (no coincide con el
  original: se guarda aparte, con <i>con_diferencias</i> en el nombre, y el archivo anterior no se toca), <i>Sin acceso</i>, <i>Error</i> o <i>Cancelado</i>.</p>
</section>

<section id="preguntas">
  <h2>Preguntas frecuentes</h2>
  <details open><summary>¿Cómo sé que los datos quedaron iguales?</summary>
    <p>Mirá el indicador <b>Verificación</b>: si dice <i>Correcta</i>, el archivo nuevo tiene la misma cantidad de
    filas y de columnas que el original, y los valores comparados coinciden. En archivos de hasta 5.000 filas se
    comparan todas; en los más grandes, unas 1.000 filas del principio, del medio y del final.</p>
  </details>
  <details><summary>El aviso dice que ningún separador está libre</summary>
    <p>Pasa cuando los textos tienen de todo: punto y coma, comas, barras y otros signos. No es un error. Los textos
    van entre comillas, así que <b>Excel y Power BI</b> leen bien el archivo con cualquier separador.</p>
    <p>Si el CSV va a otro sistema, usá el separador que sugiere la aplicación: es el que aparece en menos textos.
    Si además hay textos con saltos de línea, ese sistema tiene que respetar las comillas; si no, conviene
    <b>Parquet</b>.</p>
  </details>
  <details><summary>¿Puedo borrar el archivo .qvd después de convertirlo?</summary>
    <p>La aplicación no lo necesita más, pero te recomendamos conservarlo como respaldo, al menos hasta comprobar
    que el archivo nuevo te sirve.</p>
  </details>
  <details><summary>La conversión tarda mucho</summary>
    <p>Los archivos de varios gigabytes pueden tardar varios minutos. La ventana muestra cuánto falta. La
    aplicación usa todos los núcleos de la PC, así que en una computadora con más núcleos termina antes; en una
    con pocos funciona igual, aunque tarda más. Guardar el resultado en tu disco local, en lugar de una
    carpeta de red, también ayuda.</p>
  </details>
  <details><summary>Dice que el archivo está dañado o incompleto</summary>
    <p>Suele pasar cuando la copia del archivo se cortó, o cuando QlikView todavía lo estaba generando. Volvé a
    copiarlo, o pedí que lo generen de nuevo, y probá otra vez.</p>
  </details>
  <details><summary>Dice que no se puede guardar o que no tiene acceso</summary>
    <p>Puede que el archivo de salida esté abierto en otro programa, como Excel, o que no tengas permiso para
    escribir en esa carpeta. Cerralo, o elegí otra carpeta de salida.</p>
  </details>
  <details><summary>Cerré la ventana mientras convertía</summary>
    <p>La aplicación pregunta antes de cerrar si hay un proceso en curso. Si confirmás, cancela todo y no deja
    archivos a medias.</p>
  </details>
</section>

<section id="actualizar">
  <h2>Actualizar la aplicación</h2>
  <p>En el menú <b>Ayuda</b>, arriba a la derecha, <b>Buscar actualizaciones…</b> consulta si hay una versión nueva.
  Además, al abrirse, la aplicación lo averigua sola y, si la hay, lo avisa debajo del nombre, sin interrumpirte. Con un clic
  en el aviso ves las novedades:</p>
  {img("21_aviso", "Aviso de versión nueva, debajo del nombre.")}
  {img("26_menu_ayuda", "El menú Ayuda.", "240px")}
  <p>Esa consulta solo pide a GitHub el número de la última versión: no envía datos tuyos ni de los archivos. Sin
  internet, no aparece nada. Para desactivarla, abrí <b>Ayuda → Cómo usar la aplicación</b> y destildá <b>Avisar si hay una versión nueva al
  abrir</b>.</p>
  {img("12_actualizar", "Pregunta antes de instalar una versión nueva.", "520px")}
  <ul>
    <li><b>Actualizar ahora:</b> descarga la versión nueva (unos 70 MB), comprueba que sea la publicada, cierra la
    aplicación, la actualiza con su guía y la vuelve a abrir. Al volver, te avisa cómo salió.</li>
    <li><b>Ver en GitHub:</b> abre la página de la versión, con todas las novedades.</li>
    <li><b>Ahora no:</b> no cambia nada.</li>
  </ul>
  <p>Antes de reemplazar los archivos, la aplicación guarda una copia. Si algo falla, vuelve a la versión anterior.
  Si todo sale bien, la conserva en una carpeta al lado, terminada en <i>.anterior</i>: podés abrirla desde ahí o
  borrarla si no la necesitás. Los archivos tuyos que estén en la carpeta del programa no se tocan. Tus opciones (carpeta de salida, formato, separador) se conservan.</p>
  <div class="nota">Si la carpeta del programa no se puede modificar (por ejemplo, en una unidad compartida de solo
  lectura), la aplicación ofrece abrir la página de descarga. Copiá la carpeta a Documentos para que pueda
  actualizarse sola.</div>
</section>

<section id="atajos">
  <h2>Atajos de teclado</h2>
  <table class="atajos">
    <tr><td><kbd>Ctrl</kbd> + <kbd>O</kbd></td><td>Agregar archivos</td></tr>
    <tr><td><kbd>Ctrl</kbd> + <kbd>Mayús</kbd> + <kbd>O</kbd></td><td>Agregar una carpeta</td></tr>
    <tr><td><kbd>Supr</kbd></td><td>Quitar de la lista el archivo seleccionado</td></tr>
    <tr><td><kbd>Ctrl</kbd> + <kbd>Enter</kbd></td><td>Convertir, en la sección Convertir; ejecutar la consulta, en Consultar</td></tr>
    <tr><td><kbd>Ctrl</kbd> + <kbd>Tab</kbd></td><td>Pasar a la sección siguiente; con <kbd>Mayús</kbd>, a la anterior</td></tr>
    <tr><td><kbd>Ctrl</kbd> + <kbd>B</kbd></td><td>Ocultar o mostrar la lista de archivos</td></tr>
    <tr><td><kbd>F2</kbd></td><td>Cambiar el nombre de la columna elegida, sobre <b>Nombre en la salida</b></td></tr>
    <tr><td><kbd>Mayús</kbd> + <kbd>Esc</kbd></td><td>Cancelar el proceso en curso</td></tr>
    <tr><td><kbd>F1</kbd></td><td>Abrir la ayuda</td></tr>
  </table>
  <p><b>Ayuda → Cómo usar la aplicación</b> abre un resumen de esta guía dentro de la aplicación. Su botón <b>Abrir guía completa</b> abre esta guía en el navegador.</p>
  {img("10_ayuda", "La ayuda incluida en la aplicación.", "560px")}
</section>

<section id="versiones">
  <h2>Historial de versiones</h2>
  <p>El número de versión aparece arriba a la izquierda de la ventana, al lado del nombre. Cada versión nueva
  incluye todas las mejoras de las anteriores.</p>
  <div class="linea">
    <article><header><span class="ver">1.10.1</span><time>2 de enero de 2027</time></header>
      <ul>
        <li><b>Archivo de salida en uso:</b> lo dice antes de empezar, y no después de escribir todo.</li>
        <li><b>CSV de un solo campo:</b> avisa si tiene valores vacíos que otro programa podría saltear.</li>
        <li><b>Línea de comandos:</b> muestra el avance, avisa si falta espacio y se detiene bien con Ctrl+C.</li>
      </ul>
    </article>
    <article><header><span class="ver">1.10.0</span><time>2 de enero de 2027</time></header>
      <ul>
        <li><b>Guardar en Excel:</b> un libro por archivo, con números y fechas, títulos fijos y filtro.</li>
        <li><b>También desde Consultar y Comparar,</b> y en las recetas.</li>
      </ul>
    </article>
    <article><header><span class="ver">1.9.0</span><time>1 de enero de 2027</time></header>
      <ul>
        <li><b>Más rápido</b> al convertir a Parquet y a CSV en GZIP, y con listas de muchos archivos.</li>
        <li><b>No se pierde trabajo:</b> pregunta antes de cerrar si hay algo preparado sin guardar.</li>
        <li><b>Sin valores de los datos</b> en el registro, el informe técnico y la constancia, salvo que lo elijas.</li>
        <li><b>CSV para Excel:</b> decimales con coma y protección de fórmulas.</li>
        <li><b>Botones en castellano</b> en todas las ventanas.</li>
      </ul>
    </article>
    <article><header><span class="ver">1.8.1</span><time>1 de enero de 2027</time></header>
      <ul>
        <li><b>Cuánto tardó cada acción:</b> la barra de abajo lo dice al terminar.</li>
        <li><b>Filas repetidas:</b> avisa si el campo elegido no puede decidir cuál queda, y qué hacer.</li>
      </ul>
    </article>
    <article><header><span class="ver">1.8.0</span><time>1 de enero de 2027</time></header>
      <ul>
        <li><b>Quitar filas</b> repetidas o con valores atípicos, viéndolas antes de decidir.</li>
        <li><b>Reemplazar valores</b> con una tabla que se puede guardar y volver a usar.</li>
        <li><b>Completar los vacíos</b> con el valor de la fila anterior.</li>
        <li><b>Acciones de Limpieza por categoría</b>, con un color y un ícono para cada una.</li>
        <li><b><a href="#calidad">CUIT y CUIL</a>:</b> Calidad comprueba si están bien escritos.</li>
        <li><b>Columnas casi vacías:</b> propone no exportarlas.</li>
        <li><b>Consultar:</b> un solo botón para guardar el resultado, y la lista de tablas se puede ocultar.</li>
      </ul>
    </article>
    <article><header><span class="ver">1.7.0</span><time>1 de enero de 2027</time></header>
      <ul>
        <li><b><a href="#comparar">Comparar dos versiones</a> de un archivo:</b> filas nuevas, eliminadas y cambiadas, con cada valor
        antes y después. Las diferencias se pueden exportar.</li>
        <li><b>Recorrido guiado:</b> un paso nuevo muestra cómo comparar.</li>
      </ul>
    </article>
    <article><header><span class="ver">1.6.1</span><time>1 de enero de 2027</time></header>
      <ul>
        <li><b>Consultas con valores al azar, la hora actual o <code>LIMIT</code>:</b> se guarda el mismo resultado que viste.</li>
        <li><b>Procesados y originales a la vez:</b> un archivo sin cambios sale una sola vez.</li>
        <li><b>Barra de tareas:</b> el programa usa su propio ícono, también después de actualizarse.</li>
      </ul>
    </article>
    <article><header><span class="ver">1.6.0</span><time>31 de diciembre de 2026</time></header>
      <ul>
        <li><b>Limpieza nueva:</b> para textos, números y fechas. Se puede completar los vacíos con el promedio, la mediana o el
        más frecuente, redondear y tratar los valores atípicos.</li>
        <li><b>Revisar sugerencias:</b> una ventana para decidir campo por campo, viendo cómo queda. También propone no exportar las
        columnas vacías o con un solo valor.</li>
        <li><b>Paneles que se ocultan</b> con una flecha, para ver mejor las tablas de Estadísticas, Calidad, Filtrar y Limpieza.</li>
        <li><b>Recorrido guiado:</b> explica las novedades de Limpieza, con ejemplos.</li>
        <li><b>Números dudosos:</b> con <code>0.125</code> muestra las dos lecturas y espera que elijas.</li>
        <li><b>Detectar HTML</b> se puede pedir solo para el archivo elegido.</li>
        <li><b>Convertir solo si cambió</b> compara el contenido de los archivos. Ya no confunde dos QVD parecidos.</li>
        <li><b>Conversiones programadas:</b> una receta también puede armar una base DuckDB sin abrir la ventana.</li>
        <li><b>Campos nuevos:</b> si un QVD regenerado trae campos que no habías elegido, avisa y no los exporta solo.</li>
        <li><b>Reglas sin campo:</b> si el campo de una regla ya no está, la regla se ve y se puede corregir.</li>
        <li><b>Fechas pegadas:</b> se toman enteras o quedan marcadas como inválidas. Nunca se recortan.</li>
        <li><b>Filtros:</b> al borrar una condición, la fórmula se renumera sola.</li>
        <li><b>Totales muy grandes</b> en Consultar: se guardan completos.</li>
      </ul></article>
    <article><header><span class="ver">1.5.0</span><time>31 de diciembre de 2026</time></header>
      <ul>
        <li><b>Recorrido guiado:</b> carteles con flechas que explican cada paso, con archivos inventados. Está en
        <b>Ayuda</b>.</li>
        <li><b>Pregunta antes de perder trabajo:</b> al quitar archivos, vaciar la lista o empezar un lote nuevo, dice qué se
        va a perder.</li>
        <li><b>Calidad más clara:</b> tarjetas con el estado de las reglas, y las filas que no cumplen a la vista, con el
        motivo.</li>
        <li><b>Sugerir…</b> muestra las reglas propuestas para que elijas cuáles agregar.</li>
        <li><b>Filtrar con recuentos:</b> cuántas filas cumplen, cuántas quedan fuera y cuántas cumple cada condición. La
        combinación se explica en palabras.</li>
        <li><b>Resultados:</b> ya no muestra el detalle de otro archivo cuando el elegido no se convirtió.</li>
        <li><b>Convertir:</b> el pie muestra el tamaño estimado de lo que se va a guardar.</li>
        <li><b>Consultar:</b> un buscador de tablas y campos. Las tablas empiezan cerradas: se abren con la flecha.</li>
        <li><b>Tipo de cada campo:</b> los desplegables de campos muestran si es número, texto o fecha.</li>
        <li><b>Archivos originales:</b> se convierten los marcados en la lista. Antes iban todos.</li>
        <li><b>Calendario:</b> en Filtrar y en Calidad, la fecha se elige o se escribe sin poner las barras.</li>
        <li><b>Informe de calidad:</b> incluye valores de ejemplo solo si lo pedís.</li>
        <li><b>Tus QVD no se pisan:</b> ninguna ventana de guardar acepta escribir sobre un archivo .qvd.</li>
        <li><b>QVD regenerado:</b> si QlikView vuelve a escribir un archivo de la lista, se lee de nuevo solo.</li>
        <li><b>Vacíos y repetidos:</b> Estadísticas, Filtrar y Calidad cuentan con el mismo criterio. Un texto con solo
        espacios es vacío.</li>
      </ul>
    </article>
    <article><header><span class="ver">1.4.1</span><time>31 de diciembre de 2026</time></header>
      <ul>
        <li><b>Actualizar no toca tus archivos:</b> si guardaste algo en la carpeta del programa, queda ahí. Si una
        actualización anterior lo dejó solo en la copia, al abrirse la aplicación ofrece devolverlo.</li>
        <li><b>Fechas fuera de rango:</b> una fecha posterior al año 9999 ya no frena el archivo. Queda vacía y se avisa.</li>
        <li><b>Estadísticas:</b> el porcentaje del valor más frecuente es el mismo en la tabla, el gráfico y los
        informes: sobre las filas con dato.</li>
        <li><b>CSV grandes:</b> la verificación cuenta todas las filas y mira también el centro y el final.</li>
        <li><b>Ocultar valores</b> tapa también los datos que aparecen en los errores de las consultas.</li>
        <li><b>Listas de números con decimales:</b> se separan con punto y coma, por ejemplo <code>1,5; 2,5</code>.</li>
        <li><b>Convertir:</b> la lista, las tarjetas, el pie y el botón dicen siempre lo mismo.</li>
      </ul>
    </article>
    <article><header><span class="ver">1.4.0</span><time>31 de diciembre de 2026</time></header>
      <ul>
        <li><b>Elegir qué convertir con casillas:</b> archivos procesados, consulta y archivos originales, solos o juntos.
        Cada opción dice qué se exporta y cuántas filas tiene.</li>
        <li><b>Archivos originales</b> también en Parquet y CSV, y no solo en DuckDB.</li>
        <li><b>Todo en Resultados:</b> también la consulta, con su SQL y los filtros que se aplicaron.</li>
        <li><b>Abrir carpeta</b> muestra el archivo ya seleccionado.</li>
        <li><b>Consultar:</b> las tablas y los campos con filtro se distinguen a simple vista.</li>
        <li>El contorno del <b>control activo</b> es verde.</li>
      </ul>
    </article>
    <article><header><span class="ver">1.3.0</span><time>30 de diciembre de 2026</time></header>
      <ul>
        <li><b>Consultas con filtros:</b> usan solo las filas que cumplen los filtros de <b>Preparar salida</b>. Si un archivo
        tiene filtro, la misma consulta puede dar otro número que antes. Con <b>Originales completos</b> se usan todas.</li>
        <li><b>Convertir el resultado de una consulta</b> desde <b>Convertir</b>, con el formato y la carpeta que elijas.</li>
        <li><b>Base DuckDB</b> como formato: todos los archivos en una sola base, con una tabla por archivo.</li>
        <li><b>Originales, a DuckDB:</b> toda la lista, completa, en una base.</li>
      </ul>
    </article>
    <article><header><span class="ver">1.2.0</span><time>30 de diciembre de 2026</time></header>
      <ul>
        <li><b>Seis secciones</b> en lugar de tres pestañas: Archivos, Explorar, Preparar salida, Consultar, Convertir y
        Resultados. La lista de archivos queda siempre a la izquierda, y se puede ocultar.</li>
        <li><b>Limpieza de textos:</b> quitar espacios, HTML o signos de moneda, y convertir textos en números o fechas.</li>
        <li><b>Vista de salida:</b> las primeras filas tal como van a quedar, con las limpiezas y el filtro aplicados.</li>
        <li><b>Gráficos</b> al lado de las estadísticas, con diagrama de caja y largo de los textos.</li>
        <li><b>Corrector de consultas:</b> marca el error y propone cómo arreglarlo. También hay ejemplos nuevos.</li>
        <li><b>Varias columnas a la vez:</b> se eligen con Ctrl o Mayús y se tildan juntas.</li>
        <li><b>Qué se va a escribir:</b> antes de convertir, una tabla muestra cada archivo que se va a generar.</li>
        <li><b>Nombres en la tabla:</b> se cambian con doble clic, sin abrir otra ventana.</li>
        <li><b>Marcas en la lista:</b> cada archivo dice si tiene filtro, columnas sin exportar u otros cambios.</li>
        <li>La <b>rueda del mouse</b> desplaza la página y ya no cambia las opciones por accidente.</li>
        <li><b>Buscar actualizaciones</b> pasa al menú <b>Ayuda</b>.</li>
      </ul>
    </article>
    <article><header><span class="ver">1.1.1</span><time>se publica con la 1.2.0</time></header>
      <ul>
        <li><b>Actualizar</b> funciona también en redes que revisan los archivos antes de entregarlos: espera más tiempo y, si
        la descarga se corta, reintenta sola.</li>
        <li>La ventana entra en <b>pantallas chicas</b>: los botones de abajo quedan a la vista y el resto se desplaza.</li>
        <li><b>Resultados</b> y <b>Registro</b> ofrecen solo las acciones que sirven para lo que se ve.</li>
        <li>Los tiempos cortos se muestran en segundos, y los textos de ayuda se leen mejor.</li>
        <li>El botón <b>Actualizar</b> pasa a llamarse <b>Buscar actualizaciones</b>.</li>
      </ul>
    </article>
    <article><header><span class="ver">1.1.0</span><time>29 de diciembre de 2026</time></header>
      <ul>
        <li><b>Gráficos</b> de cada campo: distribución de números y fechas, y valores más frecuentes.</li>
        <li><b>Reglas de calidad</b> con errores y avisos, sugerencias e informe para compartir. Se guardan en la receta.</li>
        <li><b>Comparar</b> las estadísticas de dos archivos.</li>
        <li><b>Información técnica</b> del QVD: quién lo generó, cuándo y de dónde salieron los datos.</li>
      </ul>
    </article>
    <article><header><span class="ver">1.0.0</span><time>29 de diciembre de 2026</time></header>
      <ul>
        <li><b>Pestaña Consultar:</b> preguntas en SQL sobre uno o varios archivos, sin convertirlos.</li>
        <li>La pestaña de resultados pasa al tercer lugar y se llama <b>Resultado de la conversión</b>.</li>
        <li><b>Ejemplos</b> que escriben la consulta: contar, buscar duplicados, cruzar y unir archivos.</li>
        <li><b>Cruces sugeridos</b> por los campos que los archivos tienen en común.</li>
        <li><b>Exportar el resultado</b> a Parquet, CSV o una base DuckDB.</li>
        <li><b>Aviso de versión nueva</b> en la cabecera al abrir. Se puede desactivar desde la Ayuda.</li>
        <li><b>Cancelar es más rápido</b> con textos muy grandes, también al convertir.</li>
      </ul></article>
    <article><header><span class="ver">0.9.0</span><time>28 de diciembre de 2026</time></header>
      <ul>
        <li><b>Recetas:</b> guardan los campos, los filtros y las opciones para repetir una conversión igual, también
        de forma programada, sin abrir la aplicación.</li>
        <li><b>Cambiar campo:</b> otro nombre en la salida y, si el campo guarda un número y un texto, elegir cuál
        exportar, o los dos.</li>
        <li><b>Copiar campos y filtro</b> de un archivo a los demás.</li>
        <li><b>Convertir solo si cambió:</b> omite los archivos que siguen iguales.</li>
        <li><b>Constancia</b> de cada conversión, con la huella SHA-256 de los archivos.</li>
      </ul></article>
    <article><header><span class="ver">0.8.0</span><time>28 de diciembre de 2026</time></header>
      <ul>
        <li><b>Verificar todas las filas:</b> una casilla nueva compara el archivo entero con el original, y no solo
        una muestra. En archivos grandes tarda más.</li>
        <li>Los resultados dicen siempre si se comparó una muestra o todas las filas.</li>
        <li>Al actualizar, la versión anterior queda guardada en una carpeta al lado, por si necesitás volver.</li>
        <li>La aplicación ocupa menos espacio y se descarga más rápido.</li>
      </ul></article>
    <article><header><span class="ver">0.7.1</span><time>28 de diciembre de 2026</time></header>
      <ul>
        <li><b>Más seguro:</b> si el resultado no coincide con el original, se guarda aparte y no reemplaza al
        archivo que ya tenías.</li>
        <li>Avisa cuando un campo guarda un número y un texto con otro formato, como <i>$ 1.234,50</i>, porque se
        exporta el texto.</li>
        <li><b>Ocultar valores:</b> al copiar o guardar el registro, los datos no se incluyen.</li>
      </ul></article>
    <article><header><span class="ver">0.7.0</span><time>22 de diciembre de 2026</time></header>
      <ul>
        <li><b>Exportar solo una parte:</b> elegí qué columnas y qué filas van a la salida.</li>
        <li><b>Filtrar</b> por fechas, números o palabras, con condiciones que se combinan con Y, O y NO.</li>
        <li><b>Contar filas</b> y ver las primeras que cumplen antes de convertir.</li>
      </ul>
    </article>
    <article><header><span class="ver">0.6.0</span><time>22 de diciembre de 2026</time></header>
      <ul>
        <li><b>Estadísticas</b> de cada campo sin convertir el archivo, que se pueden exportar a CSV o HTML.</li>
        <li><b>Vista previa</b> de las primeras 100 filas.</li>
        <li>Convertir a Parquet archivos con textos largos tarda mucho menos.</li>
        <li><b>Registro de ejecución</b> renovado: pasos, tiempos y errores de cada tarea, para copiar o guardar.</li>
        <li>En la tabla de campos, <b>Símbolos</b> pasó a llamarse <b>Distintos</b>.</li>
        <li>Tamaño estimado de la salida y aviso si puede no entrar en el disco.</li>
      </ul></article>
    <article><header><span class="ver">0.5.0</span><time>21 de diciembre de 2026</time></header>
      <ul>
        <li><b>Mucho más rápida</b> con CSV en ZIP y HTML limpio: usa todos los núcleos de la PC. Un archivo de
        10 GB pasó de casi 18 minutos a unos 6 y medio, con el mismo resultado.</li>
        <li>En una PC con pocos núcleos funciona como antes.</li>
        <li>Las tarjetas del resumen de resultados tienen un ícono y los textos centrados.</li>
      </ul></article>
    <article><header><span class="ver">0.4.0</span><time>21 de diciembre de 2026</time></header>
      <ul>
        <li><b>Actualizar:</b> un botón junto a <b>Ayuda</b> consulta si hay una versión nueva y, si aceptás, la
        instala sola.</li>
        <li>Los botones de la ayuda y el de <b>Usar</b> separador se ven como botones.</li>
      </ul></article>
    <article><header><span class="ver">0.3.1</span><time>21 de diciembre de 2026</time></header>
      <ul>
        <li>Esta guía viaja siempre junto al programa y se abre desde la ayuda: <b>Ayuda</b> o <b>F1</b>, y
        después <b>Abrir guía completa</b>.</li>
      </ul></article>
    <article><header><span class="ver">0.3.0</span><time>21 de diciembre de 2026</time></header>
      <ul>
        <li><b>Revisión del separador:</b> al elegir CSV, avisa si el separador aparece dentro de los textos y
        sugiere otro. También avisa si hay textos con saltos de línea.</li>
        <li>Antes de convertir, pregunta si el separador elegido aparece en los datos.</li>
      </ul></article>
    <article><header><span class="ver">0.2.2</span><time>21 de diciembre de 2026</time></header>
      <ul>
        <li><b>CSV listo para Excel:</b> se abre con doble clic y las tildes y eñes se ven bien.</li>
        <li>Las dos listas de la primera pestaña quedan alineadas en cualquier pantalla.</li>
      </ul></article>
    <article><header><span class="ver">0.2.1</span><time>16 de diciembre de 2026</time></header>
      <ul>
        <li>Las dos listas de la primera pestaña quedan alineadas, a la misma altura.</li>
        <li>La lista de archivos indica cuántos hay y cuántos se van a convertir.</li>
      </ul></article>
    <article><header><span class="ver">0.2.0</span><time>16 de diciembre de 2026</time></header>
      <ul>
        <li><b>Resultados más claros:</b> el tipo sugerido y el detalle van en columnas separadas, cada tipo tiene
        su etiqueta (123, ABC, FECHA, S/N) y los indicadores dicen cuánto se redujo el tamaño y cuántas
        diferencias hubo.</li>
        <li><b>Resumen del lote:</b> al convertir varios archivos, se ve el resultado de cada uno en una tabla.</li>
        <li><b>Botones según la pestaña:</b> en Resultados aparecen <i>Volver a configuración</i> y
        <i>Nuevo lote</i>; la barra de progreso se muestra solo mientras se convierte.</li>
        <li><b>Recuerda tus opciones:</b> carpeta de salida, formato y tamaño de la ventana.</li>
        <li><b>Estados con los mismos nombres</b> en toda la aplicación.</li>
        <li>Aspecto más prolijo: esquinas redondeadas y botones más fáciles de distinguir.</li>
        <li>El botón <i>Autodetectar HTML</i> explica qué hace al pasar el mouse.</li>
      </ul></article>
    <article><header><span class="ver">0.1.0</span><time>16 de diciembre de 2026</time></header>
      <p>Primera versión numerada.</p>
      <ul>
        <li><b>Nuevo aspecto</b> en verde, con números en formato argentino (1.081 en vez de 1,081).</li>
        <li><b>Más segura:</b> pregunta antes de reemplazar archivos, no confunde archivos con el mismo nombre y,
        si cancelás, conserva la versión anterior.</li>
        <li><b>Más rápida</b> al describir archivos grandes.</li>
        <li><b>Errores explicados con claridad:</b> detecta archivos dañados apenas se agregan y dice qué hacer.</li>
        <li><b>Limpieza de HTML más confiable:</b> solo se ofrece en columnas de texto y avisa si algo no se limpió.</li>
        <li><b>CSV:</b> rechaza separadores que generarían un archivo ilegible.</li>
        <li><b>Accesible:</b> se puede usar con el teclado, y los controles tienen nombres para lectores de pantalla.</li>
      </ul></article>
  </div>
</section>
"""

INDICE = [
    ("que-es", "¿Qué es?"), ("abrir", "Antes de empezar"), ("paso1", "1 · Agregar archivos"),
    ("conocer", "Conocer los datos"), ("parte", "Exportar una parte"), ("paso2", "2 · Limpiar los datos"), ("paso3", "3 · Dónde y cómo guardar"), ("paso4", "4 · Convertir"),
    ("paso5", "5 · Revisar resultados"), ("consultar", "Consultar"), ("calidad", "Calidad de datos"), ("comparar", "Comparar versiones"), ("recetas", "Recetas"), ("estados", "Estados"), ("preguntas", "Preguntas frecuentes"),
    ("actualizar", "Actualizar"), ("atajos", "Atajos de teclado"), ("versiones", "Historial de versiones"),
]

CSS = """
:root { --verde:#1F6B45; --verde-osc:#175236; --fondo:#F3F5F4; --texto:#1D2A24; --suave:#5B6A63;
        --borde:#D5DDD8; --naranja:#C2410C; }
* { box-sizing:border-box; }
html { scroll-behavior:smooth; scroll-padding-top:16px; }
body { margin:0; font-family:"Segoe UI", system-ui, sans-serif; font-size:16px; line-height:1.6;
       color:var(--texto); background:var(--fondo); }
header.portada { background:var(--verde-osc); color:#fff; padding:40px 24px 36px; }
header.portada .marco { max-width:1180px; margin:0 auto; }
header.portada h1 { margin:0; font-size:2.1rem; letter-spacing:-.01em; }
header.portada p { margin:.4rem 0 0; opacity:.9; font-size:1.1rem; }
header.portada .version { display:inline-block; margin-top:14px; padding:3px 10px; border-radius:999px;
       background:rgba(255,255,255,.16); font-size:.85rem; }
.contenedor { max-width:1180px; margin:0 auto; padding:28px 24px 64px; display:grid;
       grid-template-columns:230px minmax(0,1fr); gap:36px; align-items:start; }
nav { position:sticky; top:16px; font-size:.92rem; }
nav b { display:block; color:var(--suave); font-size:.78rem; text-transform:uppercase; letter-spacing:.06em;
       margin:0 0 8px 10px; }
nav a { display:block; padding:6px 10px; border-radius:6px; color:var(--texto); text-decoration:none; }
nav a:hover { background:#E2E9E5; }
nav a.activo { background:#DCEBE2; color:var(--verde-osc); font-weight:600; }
main section { background:#fff; border:1px solid var(--borde); border-radius:10px; padding:28px 32px;
       margin-bottom:24px; }
h2 { margin:0 0 14px; font-size:1.5rem; color:var(--verde-osc); line-height:1.3; }
h3 { margin:28px 0 8px; font-size:1.15rem; }
p, ul, ol { margin:0 0 14px; }
li { margin-bottom:5px; }
code { font-family:Consolas, monospace; font-size:.9em; background:#EEF2F0; padding:1px 5px; border-radius:4px; }
.paso { display:inline-block; background:var(--verde); color:#fff; font-size:.8rem; font-weight:600;
       padding:2px 10px; border-radius:999px; vertical-align:middle; margin-right:6px; position:relative; top:-2px; }
.opcional { font-size:.8rem; font-weight:500; color:var(--suave); border:1px solid var(--borde);
       padding:1px 8px; border-radius:999px; vertical-align:middle; position:relative; top:-2px; }
.tarjetas { display:grid; grid-template-columns:repeat(3,1fr); gap:12px; margin:20px 0; }
.tarjetas div { background:#F1F7F3; border:1px solid #CFE3D6; border-radius:8px; padding:14px 16px; }
.tarjetas b { display:block; color:var(--verde-osc); font-size:1.05rem; }
.tarjetas span { color:var(--suave); font-size:.95rem; }
.nota { border-left:4px solid #8AA59A; background:#F4F7F5; padding:12px 16px; border-radius:0 6px 6px 0;
       margin:16px 0; }
.nota.ok { border-color:var(--verde); background:#EEF6F1; }
.nota.aviso { border-color:#B45309; background:#FFF7ED; }
.requisitos { color:var(--suave); font-size:.92rem; }
figure { margin:18px 0 10px; }
figure img { display:block; width:100%; height:auto; border:1px solid var(--borde); border-radius:6px;
       box-shadow:0 2px 10px rgba(20,33,27,.07); cursor:zoom-in; }
figcaption { color:var(--suave); font-size:.88rem; margin-top:6px; }
ol.leyenda { list-style:none; padding:0; margin:12px 0 18px; display:grid; gap:8px; }
ol.leyenda li { display:flex; gap:12px; align-items:flex-start; margin:0; }
ol.leyenda .n { flex:none; width:24px; height:24px; border-radius:50%; background:var(--naranja); color:#fff;
       font-size:.8rem; font-weight:700; display:flex; align-items:center; justify-content:center; margin-top:2px; }
table { border-collapse:collapse; width:100%; margin:10px 0 16px; font-size:.95rem; }
th, td { text-align:left; vertical-align:top; padding:9px 12px; border-bottom:1px solid var(--borde); }
table.comparar thead th { background:#EEF3F0; }
table.comparar tbody th { width:170px; color:var(--suave); font-weight:600; }
table.etiquetas td:first-child, table.estados td:first-child { width:150px; }
.chip { display:inline-block; min-width:52px; text-align:center; background:#1F6B45; color:#fff;
       font-size:.78rem; font-weight:600; padding:2px 8px; border-radius:4px; }
.est { display:inline-block; padding:2px 10px; border-radius:999px; background:#E7ECE9; font-weight:600;
       font-size:.88rem; }
.est.ok { background:#DCEFE3; color:#175236; } .est.aviso { background:#FDEBD3; color:#8A4B00; }
.est.error { background:#FADBD8; color:#A32018; }
details { border:1px solid var(--borde); border-radius:8px; padding:0 16px; margin-bottom:10px; }
details[open] { padding-bottom:4px; }
summary { cursor:pointer; padding:12px 0; font-weight:600; }
kbd { font-family:inherit; font-size:.85rem; background:#F4F6F5; border:1px solid #C9D2CD;
       border-bottom-width:2px; border-radius:4px; padding:1px 7px; }
table.atajos td:first-child { width:260px; white-space:nowrap; }
.linea { border-left:3px solid #CFE3D6; margin-left:8px; padding-left:24px; }
.linea article { position:relative; margin-bottom:24px; }
.linea article::before { content:""; position:absolute; left:-32px; top:7px; width:13px; height:13px;
       border-radius:50%; background:var(--verde); border:3px solid #fff; box-shadow:0 0 0 1px var(--verde); }
.linea header { display:flex; align-items:baseline; gap:12px; margin-bottom:6px; }
.ver { font-size:1.15rem; font-weight:700; color:var(--verde-osc); }
time { color:var(--suave); font-size:.9rem; }
.visor { position:fixed; inset:0; background:rgba(15,25,20,.85); display:none; align-items:center;
       justify-content:center; padding:24px; cursor:zoom-out; z-index:10; }
.visor.abierto { display:flex; }
.visor img { max-width:100%; max-height:100%; border-radius:6px; background:#fff; }
footer { text-align:center; color:var(--suave); font-size:.85rem; padding:0 24px 40px; }
@media (max-width:860px) {
  .contenedor { grid-template-columns:1fr; } nav { position:static; }
  .tarjetas { grid-template-columns:1fr; } main section { padding:22px 18px; }
}
@media print {
  nav, .visor { display:none !important; } .contenedor { display:block; padding:0; }
  body { background:#fff; } main section { break-inside:avoid-page; border:none; padding:0 0 12px; }
  details { border:none; padding:0; } details > *:not(summary) { display:block; }
  figure img { box-shadow:none; }
}
"""

JS = """
const visor = document.querySelector('.visor'), grande = visor.querySelector('img');
document.querySelectorAll('figure img').forEach(i => i.addEventListener('click', () => {
  grande.src = i.src; grande.alt = i.alt; visor.classList.add('abierto');
}));
visor.addEventListener('click', () => visor.classList.remove('abierto'));
document.addEventListener('keydown', e => { if (e.key === 'Escape') visor.classList.remove('abierto'); });
const enlaces = [...document.querySelectorAll('nav a')];
const marcar = new IntersectionObserver(es => es.forEach(e => {
  if (e.isIntersecting) enlaces.forEach(a => a.classList.toggle('activo', a.hash === '#' + e.target.id));
}), { rootMargin: '-20% 0px -70% 0px' });
document.querySelectorAll('main section').forEach(s => marcar.observe(s));
window.addEventListener('beforeprint', () => document.querySelectorAll('details').forEach(d => d.open = true));
"""

indice = "".join(f'<a href="#{i}">{t}</a>' for i, t in INDICE)
html = f"""<!DOCTYPE html>
<html lang="es-AR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Guía de uso de ConversorQVD</title>
<style>{CSS}</style>
</head>
<body>
<header class="portada"><div class="marco">
  <h1>Guía de uso de ConversorQVD</h1>
  <p>Cómo convertir archivos de QlikView a Parquet, CSV, Excel o DuckDB, paso a paso.</p>
  <span class="version">Versión {VERSION}</span>
</div></header>
<div class="contenedor">
  <nav aria-label="Contenido"><b>Contenido</b>{indice}</nav>
  <main>{CUERPO}</main>
</div>
<footer>Guía de uso de ConversorQVD {VERSION} · Las capturas usan archivos de ejemplo.</footer>
<div class="visor" role="dialog" aria-label="Imagen ampliada"><img alt=""></div>
<script>{JS}</script>
</body>
</html>
"""
assert not re.search(r"\{[a-z_]+\}", html.replace("{ ", "")), "quedó un marcador sin completar"
DESTINO.write_text(html, encoding="utf-8")
print(DESTINO, round(DESTINO.stat().st_size / 1024), "KB")
