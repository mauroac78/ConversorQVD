# Cambios de ConversorQVD

## 1.10.1 (02/01/2027)

- **Archivo de salida en uso:** si otro programa lo tiene abierto, lo dice antes de empezar, en todos los formatos. Antes escribía todo, decía «Convertido» y recién después fallaba. En la consola, además, culpaba al QVD.
- **Avance en la consola:** muestra cuántas filas lleva y cuánto falta. Si la salida va a un archivo o a una tarea programada, no aparece.
- **Ctrl+C en la consola:** se detiene con un mensaje breve y el código de salida 130, sin seguir con los demás archivos. Antes mostraba un error interno.
- **Espacio en el disco:** la consola avisa antes de escribir si la salida puede no entrar. La ventana ya lo hacía.
- **CSV de un solo campo con valores nulos:** avisa que cada nulo es una línea vacía, porque algunos programas la saltean.
- **Parquet con gzip:** la ayuda aclara que tarda unas cuatro veces más que zstd y ocupa casi lo mismo.

## 1.10.0 (02/01/2027)

- **Guardar en Excel:** un formato nuevo en **Convertir**. Hace un libro `.xlsx` por archivo, con los títulos fijos y los botones para filtrar. Los números, las fechas y los verdadero o falso llegan como tales, y los ceros a la izquierda de un código se conservan. Un millón de filas lleva unos segundos, y se verifica contra el QVD como los demás formatos.
- **También desde otras secciones:** el resultado de una consulta, las diferencias de **Comparar** y las filas quitadas se pueden guardar en Excel. En la línea de comandos, `--format xlsx`, o `-o resultado.xlsx` con `--query`.
- **Si no entra, avisa antes:** una hoja de Excel admite 1.048.575 filas de datos. Si un archivo tiene más, **Qué se va a escribir** lo dice, y los demás se convierten igual.
- **Nada cambia sin aviso:** los números de más de 15 cifras van como texto, porque Excel les cambiaría las últimas. Las fechas anteriores a marzo de 1900, que Excel no admite, también. **Resultados** dice en qué campos pasó.
- **Textos que parecen fórmulas:** un `=1+1` se ve tal cual, sin que Excel lo ejecute.
- **Libro abierto:** si está abierto en Excel, lo dice antes de empezar.
- **Guía de uso:** la de la 1.9.0 decía ser de la 1.8.1 y le faltaban sus novedades.
- **Recetas:** una que guarda en Excel se abre con la 1.10.0 o una posterior.

## 1.9.0 (01/01/2027)

**Más rápido**

- **Convertir a Parquet:** la descripción de cada campo tarda mucho menos, con las mismas recomendaciones. Un archivo de un millón de filas se convierte en la mitad del tiempo o menos.
- **CSV en GZIP:** se comprime con todos los núcleos, como ya lo hacía el ZIP.
- **Listas largas:** agregar 300 archivos lleva menos de un segundo. Antes, varios.
- **Textos muy largos:** se usa mucha menos memoria.

**No se pierde trabajo**

- **Cerrar, actualizar o abrir una receta:** si preparaste filtros, limpiezas o reglas que no están guardados en una receta, pregunta antes.
- **Archivos en la red:** si la carpeta tarda en responder, la ventana no se congela y se puede cancelar.
- **Un error inesperado** ya no deja el programa ocupado sin poder cerrarlo.
- **Al cancelar,** en Resultados aparecen también los archivos que no llegaron a empezar.
- **Archivos tuyos:** ni convertir ni actualizar borran archivos ajenos que tengan un nombre parecido a los temporales. Dos ventanas pueden guardar en la misma carpeta.

**Datos más cuidados**

- **Sin valores en los archivos de control:** `--log`, el informe técnico y la constancia ya no muestran con qué se filtró ni ejemplos de los datos. Para incluirlos: **Incluir valores de los datos**, o `--include-values`. La constancia igual detecta si cambiaste un filtro.
- **CSV para Excel:** dos opciones nuevas, apagadas al empezar. **Decimales con coma** escribe 1234,5. **Proteger fórmulas** evita que Excel ejecute un texto que empieza con `=`, `+`, `-` o `@`.
- **Campos con el mismo nombre:** se les agrega un número y se avisa. Antes la conversión a Parquet fallaba.
- **Filas de más:** si el archivo sigue después de la última fila que declara, se avisa.
- **Vacío y nulo:** la verificación de un CSV ahora los distingue también en la muestra.
- **Redondeos:** ya no queda `-0`.

**Pantalla y actualización**

- **Botones en castellano** en todas las ventanas: Sí, No, Aceptar, Cancelar.
- **Escalas de 125, 150 y 175 %:** la ventana se ve del tamaño que corresponde.
- **Nombres más claros:** **Describir cada campo**, **Guardar informe técnico (JSON)** y, en Consultar, **Elegir formato y guardar…**.
- **Actualizar:** ya no falla con «403». GitHub limita las consultas por hora de cada conexión, y ahora no se usa esa vía.
- **Licencias:** el portable lleva la del programa y las de las bibliotecas que incluye.
- **Línea de comandos:** `--include-values`, `--csv-decimal-comma` y `--csv-safe-formulas`. Una receta que usa alguna de estas opciones se abre con la 1.9.0 o una posterior.

## 1.8.1 (01/01/2027)

- **Cuánto tardó cada acción:** al terminar, la barra de abajo dice el tiempo total de las estadísticas, la calidad, el filtro, las filas repetidas, la comparación, la detección de HTML y las consultas. Antes lo decía solo al convertir.
- **Filas repetidas, sin ningún campo que decida:** si elegís **La de mayor valor en…** y ningún campo es numérico ni fecha, se explica el motivo y qué hacer. Antes pedía elegir un campo de una lista vacía.
- **Filas repetidas que siempre empatan:** se avisa si el campo que decide cuál queda también tiene que coincidir. En ese caso queda siempre la primera del archivo.

## 1.8.0 (01/01/2027)

- **Quitar filas repetidas:** en **Limpieza → Filas**, **Buscar** encuentra las que se repiten en toda la fila o en los campos que elijas, y las muestra. Nada se quita hasta que lo decidas. Puede quedar la primera, la última o la de mayor valor en un campo, por ejemplo la fecha más reciente. Se comparan los valores ya limpios: si se quitan los espacios, `Ana` y `Ana ` son la misma.
- **Quitar filas con valores atípicos:** en el mismo lugar, para los campos numéricos que elijas. Se puede combinar con las repetidas y con el filtro, y siempre se ve cuántas filas quedan. Las quitadas se pueden guardar en otro archivo.
- **Marcar en vez de quitar:** las filas repetidas y las que tienen atípicos se pueden dejar, con una columna de verdadero o falso que dice cuáles son: `REPETIDA` y `ATIPICO`. Se cambia entre dejar, marcar y quitar sin volver a buscar.
- **Cambiar el tipo de dato:** en Limpieza, un campo se pasa a número, fecha, verdadero o falso, o texto.
- **Números con coma y con punto en el mismo campo:** el formato **Ambos** lee cada valor con su separador. Lo que se puede leer de dos maneras, como «1.234», queda vacío y se avisa.
- **Números muy chicos:** un valor como 0,00000007 ya no se ve como 0,0000. Siempre se guardó completo: era solo la forma de mostrarlo.
- **Consultas que cruzan tablas:** si un campo está en las dos, el segundo lleva el nombre de su tabla, como `ID_CLIENTES`, en lugar de `ID_2`.
- **Reemplazar valores:** una tabla con lo que dice un campo y lo que debe decir. Muestra cada valor con sus filas y propone unir los que se distinguen solo por mayúsculas, tildes, espacios o signos. La tabla se guarda en CSV y se usa en otros archivos.
- **Completar con el valor anterior:** para planillas donde el dato está solo en la primera fila de cada grupo.
- **Acciones por categoría:** el buscador de Limpieza las agrupa, con un color y un ícono para cada una.
- **CUIT y CUIL:** una regla de **Calidad** comprueba que tengan 11 dígitos y el verificador correcto, escritos con guiones, barras, puntos o sin nada. Cada fila que no cumple dice por qué. **Sugerir…** la propone si el campo parece tener CUIT.
- **Marcar o quitar las filas que no cumplen una regla:** en **Calidad**, cada regla puede agregar una columna de verdadero o falso, como `CUIT_ERROR`, o dejar esas filas afuera de la salida.
- **E-mail:** una regla de **Calidad** comprueba que tengan la forma `nombre@dominio.com` y dice qué está mal en cada uno. También está en **Filtrar** y en **Limpieza**.
- **Filtrar por CUIT:** en **Filtrar** hay condiciones para quedarse con los CUIT válidos o con los que no lo son, y en **Limpieza**, una acción que vacía los que están mal.
- **Columnas casi vacías:** se propone no exportar las que tienen dato en menos del 1 % de las filas.
- **Consultar, más simple:** **Guardar resultado…** reemplaza a **Convertir resultado** y al menú **Exportar**, que hacían lo mismo. La lista de tablas se puede ocultar con una flecha.
- **Encabezado más claro:** ya no aparecen el nombre interno de la tabla ni las etiquetas **Original** y **Salida**, que parecían botones.
- **Sugerencias que no se confunden:** la tabla de Limpieza dice «Se sugiere: …» y deja el valor como está hasta que la apliques. Se pueden descartar, y una acción que quitás no se vuelve a sugerir.
- **Filtro incompleto:** la ayuda del archivo dice qué falta y dónde completarlo, y deja de figurar como listo para convertir.
- **Línea de comandos:** `--replace`, `--drop-duplicates`, `--keep`, `--drop-outliers`, `--mark-duplicates`, `--mark-outliers` y `--drop-original`. Las recetas que usan algo de esto se abren con la 1.8.0 o una posterior.

## 1.7.0 (01/01/2027)

- **Comparar dos versiones de un archivo:** en **Explorar → Comparar** elegís el QVD de antes, el de ahora y la clave, uno o varios campos que identifican a cada fila. Muestra cuántas filas son nuevas, se eliminaron, cambiaron o siguen iguales, y cada valor antes y después. Se comparan todas las filas de los originales, sin filtros ni limpiezas.
- **Qué campos cambiaron:** con cuántas filas en cada uno. Un clic deja a la vista solo sus cambios. También dice qué campos están en una sola de las versiones.
- **Si la clave se repite, avisa:** no compara, explica en qué archivo se repite y da un ejemplo.
- **El formato no cuenta como cambio:** si un campo pasó de número a texto, `5,50` y `5.5` son el mismo valor; también una fecha y su texto. El cambio de tipo se avisa.
- **Exportar diferencias…:** guarda todas en CSV o Parquet, con un renglón por cada valor que cambió o uno por fila con cada campo antes y después.
- **Recorrido guiado:** un paso nuevo muestra cómo comparar.

## 1.6.1 (01/01/2027)

- **Consultas con valores al azar, la hora actual o `LIMIT`:** se guarda el mismo resultado que viste, también al convertir a una base o al exportar. Antes la consulta se ejecutaba otra vez y podía dar algo distinto. Para eso, al ejecutarla se reserva el resultado completo en una carpeta temporal: si es muy grande, tarda más en aparecer. Se borra al ejecutar otra consulta o al cerrar.
- **Procesados y originales a la vez:** un archivo sin ningún cambio sale una sola vez, sin `_original` en el nombre. Si un campo guarda un número y un texto, van los dos, como en el original. Antes salían dos archivos casi iguales.
- **Ícono en la barra de tareas:** el programa se identifica ante Windows con nombre propio, para que la barra use el ícono de la ventana. Después de actualizar podía quedar uno genérico.

## 1.6.0 (31/12/2026)

- **Convertir solo si cambió, sin confusiones:** compara el contenido del QVD y de la salida. Antes miraba el tamaño y la fecha, y podía omitir otro QVD con el mismo nombre, el mismo tamaño y la misma fecha. Ahora lee los dos archivos enteros: en los muy grandes tarda más que antes, pero mucho menos que convertir.
- **Una constancia por salida:** `VENTAS.parquet.constancia.json` y `VENTAS.csv.constancia.json`. Antes el Parquet y el CSV compartían una, y al alternarlos se convertía de más. Las constancias anteriores siguen sirviendo.
- **Bases DuckDB programadas:** `--format duckdb -o ventas.duckdb` arma la base sin abrir la ventana, y las recetas también la guardan. Si falta o falla un archivo, la base anterior queda como estaba. Una receta con base se abre con la 1.6.0 o una posterior.
- **Consultas con filtros desde la línea de comandos:** `--query` admite `--filter`, y con `--recipe` usa los archivos y los filtros de la receta.
- **Opciones que se contradicen:** `--skip-verify` junto con `--verify-full` ahora avisa y no empieza. Antes no verificaba nada.
- **Informe de calidad por consola, sin datos:** `--quality` ya no incluye valores de ejemplo, igual que la ventana. Para agregarlos, `--quality-examples`.
- **Campos nuevos en un QVD regenerado:** si habías elegido qué campos exportar, los que aparecen después no se exportan solos. El archivo queda marcado con **1 campo nuevo**, y **Convertir** dice cuál es.
- **Números que se pueden leer de dos maneras:** con `0.125` o `1,234`, **Limpieza** muestra las dos lecturas y espera que elijas. Antes sugería la coma decimal, y `0.125` pasaba a ser 125.
- **«No se pudo convertir», sin falsos avisos:** un `<b>N/A</b>` que queda vacío porque así se pidió ya no cuenta como error. Un importe mal escrito, como `USD ARS 100` o `100 %%`, y un número tan chico que quedaría en cero, sí.
- **Fechas pegadas:** el campo acepta la fecha entera o deja el texto como vino, marcado como inválido. Antes, `31/12/20245` pasaba a ser 31/12/2024.
- **Reglas de calidad de un campo que ya no está:** aparecen en la tabla como **Sin campo**, para cambiarles el campo o quitarlas. Antes quedaban ocultas.
- **Limpieza nueva, para todos los campos:** textos, números y fechas. La tabla muestra un ejemplo, cómo queda, qué se le hace y si hay algo para revisar. A la derecha, las acciones del campo elegido en el orden en que se aplican, y un buscador que ofrece solo las que sirven para su tipo.
- **Completar los vacíos:** con el promedio, la mediana, el valor más frecuente o uno fijo. Se calcula con todas las filas del archivo, aunque haya un filtro, y el valor usado queda anotado en el registro.
- **Más acciones:** redondear, vaciar los valores atípicos o llevarlos al límite, quitar la hora de una fecha y dejar solo los dígitos de un texto, como en un CUIT con guiones.
- **Revisar sugerencias:** una ventana para decidir campo por campo, con el resultado de cada respuesta a la vista. Cada decisión se guarda al aceptarla, y las que no tienen avisos se pueden aceptar juntas. Nada se aplica solo. Reemplaza a **Aplicar sugerencias**.
- **Columnas que no dicen nada:** propone no exportar las que están vacías o tienen un solo valor.
- **Antes y después, a lo ancho:** la parte que cambia va marcada, también cuando está al final de un texto largo. Lo que no se puede convertir va primero. Antes de aplicar una sugerencia ya se ve cómo quedaría.
- **Paneles que se ocultan:** en **Estadísticas**, **Calidad**, **Filtrar** y **Limpieza**, una flecha en el borde del panel de la derecha lo oculta y le da el lugar a la tabla. También con `Ctrl+Mayús+B`. Cada uno se recuerda por separado, y vuelve solo al agregar una regla o una condición, o con doble clic en una fila. La flecha de la lista de archivos ahora es más chica y discreta.
- **Detectar HTML en este archivo:** el botón deja elegir entre el archivo elegido y todos los incluidos. Antes eran siempre todos.
- **Espacios y dígitos de otros alfabetos:** **Quitar espacios repetidos** también une los espacios especiales, y un número o una fecha con dígitos que no son 0-9 queda sin convertir.
- **Ocultar valores tapa más:** también los datos que citan los errores de fuera de rango y de conversión de DuckDB.
- **Filtros:** al borrar una condición, la fórmula se renumera sola y avisa si usaba la borrada. Una lista como `1,5,2,5`, que se puede leer de dos maneras, pide separar con espacios o punto y coma. Dos condiciones sobre un mismo campo ya no dan error al contar.
- **Totales muy grandes en Consultar:** una suma que no entra en 64 bits se guarda como decimal de 38 cifras. Antes la consulta fallaba al guardar.
- **Correcciones de la consulta:** reconoce `TOP` dentro de una subconsulta, y no propone un cambio que la deje peor o sin sentido.
- **El QVD cambia mientras se convierte:** se avisa siempre y queda la salida anterior. Antes se comprobaba solo al guardar la constancia.
- **`--dual` mal escrito** y dos columnas de salida con el mismo nombre avisan antes de empezar.
- **Un reporte que no se puede escribir** ya no hace figurar como fallida una conversión que salió bien.
- **Archivo tomado por otro programa:** si un QVD de la lista cambió y todavía no se puede leer, se vuelve a intentar al volver a la ventana. Antes quedaban los datos viejos.
- **Campos ocultos por el buscador:** ya no se pueden editar sin verlos, con **F2** ni con el botón.
- **Fechas:** **2026-02-31** queda como se escribió, marcada como inválida. Con el calendario abierto, los atajos con **Ctrl** vuelven a ser los de la ventana.
- **Actualizar, más seguro:** si hay que volver a la versión anterior, también quita lo que la nueva había agregado, y no abre la aplicación si quedaron archivos mezclados.
- **Detalles:** los paneles conservan el tamaño que les diste al achicar la ventana, la fila elegida se distingue mejor, las tarjetas que solo informan no se iluminan y el recorrido guiado se puede leer con un lector de pantalla.

## 1.5.0 (31/12/2026)

- **Recorrido guiado:** carteles con flechas que explican cada paso, desde agregar archivos hasta los de salida. En cada paso se resaltan la sección y la vista donde se está. Los verdes explican, los amarillos avisan y los rojos señalan lo que puede perder trabajo. Se avanza, se vuelve y se sale en cualquier momento. Se ofrece la primera vez y queda en **Ayuda**, completo o por sección. Usa una ventana de práctica con archivos inventados: los propios no se tocan, y al terminar se borra todo lo generado.
- **Pregunta antes de perder trabajo:** **Vaciar lista**, **Quitar**, **Nuevo lote**, **Quitar filtro** y **Quitar todas** dicen qué se va a perder si hay algo preparado.
- **Calidad, de un vistazo:** arriba, cuántas reglas dan error, aviso, se cumplen o están pendientes; cada tarjeta filtra la tabla. La tabla muestra el estado, las filas que no cumplen y su porcentaje. Se puede buscar por campo o regla, y ver **Solo incidencias**. La regla elegida se edita al costado.
- **Filas que no cumplen:** debajo de la tabla se ven las primeras 100, con su número de fila y el motivo. El botón abre hasta 1.000.
- **Sugerir…** muestra las reglas propuestas para elegir cuáles agregar. Antes las agregaba todas.
- **Informe de calidad sin datos:** los valores de ejemplo se incluyen solo si se tilda la casilla. Antes venía tildada.
- **Filtrar, con recuentos:** arriba, las filas originales, las que cumplen, las que quedan fuera y el porcentaje. La tabla de condiciones dice cuántas filas cumple cada una por sí sola. La condición elegida se edita al costado.
- **Calendario en los campos de fecha:** en **Filtrar** y en **Calidad**, al hacer clic en la fecha se abre un calendario, y se puede escribir a la vez: las barras se ponen solas y el mes acompaña lo escrito. La fecha queda siempre como dd/mm/aaaa. En las reglas también ofrece **Siempre «hoy»**.
- **Tipo de cada campo en los desplegables:** en **Filtrar**, en **Calidad** y en los **Ejemplos** de Consultar, cada campo lleva a la izquierda la etiqueta de su tipo: número, texto o fecha. Así se sabe qué condiciones admite.
- **Archivos originales:** convierte los marcados en la lista, igual que **Archivos procesados**, pero sin ningún cambio. **Antes llevaba toda la lista, también los desmarcados.**
- **Botones que parecen botones:** **Quitar filtro**, **Quitar todas**, **Quitar**, **Vaciar lista**, **Incluir todos** y **Excluir todos** tienen borde como los demás, y desactivados se ven todos iguales.
- **La fórmula, en palabras:** se marca si es válida y se explica qué filas incluye. Debajo aparecen las primeras filas que cumplen, y al costado, a qué salidas se aplica el filtro.
- **Filtro incompleto:** la lista de archivos ya no dice **Con filtro** si a una condición le falta algo.
- **Reglas nuevas a la vista:** al agregar una regla o una condición, queda elegida y visible.
- **Reglas con «hoy»:** la palabra se reemplaza por la fecha solo en los campos de fecha. Una regla de texto que buscaba «hoy» comparaba con la fecha.
- **Reglas mal escritas en campos vacíos:** ya no figuran como cumplidas.
- **Resultados, sin mezclar archivos:** al elegir uno que no participó del último proceso, el detalle queda vacío y lo explica. Antes seguía a la vista el de otro archivo, con sus botones activos.
- **Resultados de una base:** dice, por ejemplo, **1 base guardada · 4 tablas**, y cuánto ocupa la base entera. En una consulta, la verificación figura como **No aplica**.
- **Convertir:** el pie muestra el tamaño estimado de la salida. Antes sumaba el de los QVD, y dos veces si iban también los originales. La tarjeta **Consulta** avisa que se ejecuta de nuevo al guardar.
- **Qué va a pasar:** con solo la consulta ya no promete **Ya existe: se omite** por una casilla que no se ve, y avisa cuando se reemplaza una base.
- **Consultar:** buscador de tablas y campos. Las tablas empiezan cerradas, y se abren con la flecha. En las tablas filtradas, **con filtro** va antes que la cantidad de filas: ya no queda cortado.
- **Limpieza:** **Queda así** está al lado del ejemplo original. Antes quedaba fuera de la vista.
- **Teclado y lectores de pantalla:** el foco se distingue en el botón principal, el aviso de actualización y las casillas. Las solapas de **Explorar** y **Preparar salida** ya no se anuncian como casillas.
- **Menos ruido:** los botones que no tienen sobre qué actuar quedan inactivos, y Estadísticas no muestra títulos sin datos. El error del separador ocupa un renglón.
- **Los QVD no se pisan nunca:** ninguna ventana de guardar, ni `--log`, acepta escribir sobre un `.qvd`. Antes, eligiendo ese nombre al guardar estadísticas, el informe de calidad, el registro, una consulta o la tabla de campos, el original se perdía.
- **Guardar sin riesgo:** si un informe, una consulta o el registro no se pueden terminar de guardar, queda el archivo anterior.
- **Quitar un archivo de la lista:** los campos y el filtro a la vista ya son los del archivo que queda elegido. Antes seguían siendo los del quitado.
- **QVD regenerado con la aplicación abierta:** se vuelve a leer solo al volver a la ventana o al empezar un proceso, y se conserva lo preparado. Antes la lista seguía con las filas y los campos viejos.
- **Un mismo valor guardado de dos maneras** (1 como número y como texto): Estadísticas y la regla **no se repite** lo cuentan como uno solo, igual que la salida. En **Campos**, los distintos coinciden con Estadísticas una vez calculadas.
- **Vacíos, con un solo criterio:** Estadísticas también cuenta los textos con solo espacios, como ya hacían **Filtrar** y **Calidad**. **En esos campos el número es más alto que en la 1.4.1.**
- **Filtrar:** ya no aparece **Error inesperado** al agregar una condición después de contar, ni al pasar a un archivo que combina las suyas de otra manera.
- **QVD con la cabecera alterada:** se informa como dañado, en vez de mostrar un error interno.

## 1.4.1 (31/12/2026)

- **Actualizar no toca los archivos propios:** reemplaza solo los del programa. Antes vaciaba su carpeta: una receta o una salida guardada ahí quedaba solo en la copia `.anterior`, y la actualización siguiente la borraba. **El cambio vale para las actualizaciones que se hagan desde esta versión**: al pasar a la 1.4.1 todavía trabaja el actualizador viejo. Por eso, al abrirse, la 1.4.1 ofrece devolver los archivos propios que hayan quedado en esa copia.
- **Actualizar, más seguro:** la copia anterior se reemplaza recién cuando la nueva está completa, y si no se puede restaurar, lo dice.
- **Fechas fuera de rango:** una fecha anterior al año 1 o posterior al 9999 ya no frena la conversión, la consulta ni las estadísticas. Queda vacía, y Resultados avisa en qué campo y en cuántas filas.
- **Estadísticas, un solo porcentaje:** el del valor **Más frecuente** se calculaba sobre todas las filas en la tabla y en los informes, y sobre las que tienen dato en el gráfico. Ahora es siempre sobre las filas con dato, y el gráfico dice cuántas son y cuántas están vacías. **En los campos con nulos, la tabla y los informes dan un porcentaje más alto que en la 1.4.0.** En el CSV, la columna pasa a llamarse `% del más frecuente (sobre filas con dato)`.
- **Registro sin valores:** **Ocultar valores** también tapa los datos y la consulta que citan los errores de DuckDB, y los números sin comillas.
- **Verificación de los CSV grandes:** con más de 200.000 filas miraba solo las primeras 500 y daba por buena la cantidad. Ahora cuenta todas las filas, y la muestra incluye el centro y el final. Tarda unos segundos más por cada GB.
- **Filtros con listas de números:** `1,5, 2,5` buscaba 1, 5 y 2 sin avisar. Ahora pide separarlos con punto y coma: `1,5; 2,5`. Si falta el valor, dice qué falta, y las condiciones de números ya no dicen «es posterior a».
- **Limpieza:** quitar HTML ya no borra el texto de `a < b y c > d`. Un número de más de 15 cifras que termina en ceros ya no se convierte, porque suele ser un código.
- **Corrector SQL:** `charindex` se corrige con los valores en el orden de `instr`; para `to_char` explica qué usar, sin cambiar solo el nombre. Al reemplazar `TOP` no toca los textos entre comillas, y `parámetro := NULL` ya no se marca como error.
- **Consultar:** se cuentan bien las filas de una consulta que termina en `; -- comentario`.
- **Bases DuckDB:** no poder borrar un archivo temporal ya no descarta la base. Si no se guarda, ninguna tabla figura en ella.
- **CSV con infinitos:** la verificación ya no los toma como diferencias.
- **Convertir, sin contradicciones:** **Ir a Convertir** ya no cambia lo tildado, igual que la solapa. El pie no cuenta un archivo que el filtro deja sin filas. Con un separador inválido, el botón se desactiva. Si van los originales, un archivo desmarcado dice **Solo original**, y la tarjeta, cuántos desmarcados incluye.
- **Limpieza y buscador:** un campo que el buscador oculta deja de estar elegido.
- **CSV de estadísticas, de comparación y de campos:** un texto que Excel tomaría como fórmula lleva un apóstrofo adelante. Los datos convertidos no cambian.

## 1.4.0 (31/12/2026)

- **Convertir con casillas:** **Archivos procesados**, **Consulta** y **Archivos originales** reemplazan a la lista **Qué convertir**. Se puede tildar una, dos o las tres. Cada tarjeta dice qué se exporta y cuántas filas tiene; las que faltan saber se cuentan solas, en segundo plano.
- **Archivos originales en cualquier formato:** también a Parquet y CSV, y no solo a DuckDB. Se verifican contra el QVD, igual que los procesados. Si van junto con los procesados, llevan `_original` en el nombre.
- **Todo en Resultados:** la consulta y los originales también muestran sus filas, tamaño, campos y registro al terminar.
- **Abrir carpeta** muestra el archivo ya seleccionado. Antes solo abría la carpeta, sin señalar cuál era. Si la carpeta ya no existe, avisa.
- **Resultados dice qué filtro se aplicó** a cada archivo y a cada tabla de la consulta, también en **Resumen del lote**. **Ver consulta** despliega el SQL.
- **Una sola base DuckDB** con todo lo elegido: procesados, originales y el resultado de la consulta (tabla `RESULTADO`).
- **Consultar:** las tablas con filtro tienen el ícono en naranja, y sus campos filtrados, una marca de tres rayas. Al pasar el mouse se ve la condición.
- **Foco en verde:** el contorno del control activo ya no es azul.

## 1.3.0 (30/12/2026)

- **Consultar con filtros:** las consultas usan solo las filas que cumplen los filtros de **Preparar salida**. **La misma consulta puede dar otro resultado que en la 1.2.0** si un archivo tiene filtro. El resultado dice qué filtros se aplicaron, y con **Originales completos** se usan todas las filas, como antes. Los campos y las limpiezas elegidos no cambian las consultas. En la línea de comandos, `--query` sigue usando todas las filas.
- **Convertir el resultado de una consulta:** **Convertir resultado**, en **Consultar**, o **Qué convertir → Resultado de la consulta**, en **Convertir**. Guarda todas las filas, con el formato y la carpeta elegidos. Si después de ejecutarla cambia la consulta, un filtro o un archivo, pide ejecutarla de nuevo; nunca convierte los archivos en su lugar.
- **DuckDB como formato de salida:** los archivos incluidos van a una sola base `.duckdb`, con una tabla por archivo y los campos, nombres, filtros y limpiezas elegidos. Cada tabla se verifica contra el QVD y se vuelve a comprobar en la base. Si un archivo falla o se cancela, la base no se guarda y la anterior queda como estaba. Solo en la aplicación: las recetas y la línea de comandos siguen con Parquet y CSV.
- **Originales, a DuckDB:** en **Qué convertir**, guarda en una base todos los archivos de la lista, completos y sin nada de **Preparar salida**.
- **Bases abiertas en otro programa:** se avisa antes de empezar, y no al terminar de escribir.
- **Motor:** módulo `base_duckdb.py`.

## 1.2.0 (30/12/2026)

- **Seis secciones:** **Archivos**, **Explorar**, **Preparar salida**, **Consultar**, **Convertir** y **Resultados** reemplazan a las tres pestañas. Se pasa de una a otra en cualquier orden, también con `Ctrl+Tab`.
- **Lista de archivos a la izquierda** en todas las secciones, menos en **Consultar**. Cada archivo dice si tiene filtro, campos sin exportar, cambiados o con limpieza. Se puede ocultar con el triángulo o `Ctrl+B`, y la aplicación recuerda su ancho.
- **Archivos:** totales del lote y una tabla con lo que va a salir de cada archivo.
- **Limpieza:** vista nueva en **Preparar salida**. Quita espacios, caracteres invisibles, HTML o tildes, cambia mayúsculas, deja vacío lo que significa «sin dato» y convierte textos en números (`$ 1.234,56`, `USD 1,234.56`) o fechas. Sugiere qué hacer según una muestra y muestra ejemplos de antes y después. El resultado va en `<CAMPO>_LIMPIO`; lo que no se puede convertir queda vacío y se avisa. **Autodetectar HTML** pasa a esta vista. En la línea de comandos, `--clean`.
- **Estadísticas de lo limpio:** al calcular, se suman las columnas `_LIMPIO`. Un importe que era texto ya tiene mínimo, promedio y gráfico.
- **Gráficos al lado de las estadísticas**, con diagrama de caja para los números continuos y el largo de los textos. **Ampliar gráficos** muestra los de todos los campos.
- **Varios campos a la vez:** se eligen con `Ctrl` o `Mayús` y se tildan o destildan juntos.
- **Corrector de consultas:** señala dónde está el error y, cuando sabe cómo se arregla, ofrece **Corregir**. Ejemplos nuevos para convertir tipos y para funciones de ventana.
- **Vista de salida:** las primeras 100 filas tal como van a quedar, con los campos, nombres, filtros y limpieza elegidos. **Vista previa** pasa a mostrar siempre el original.
- **Nombre en la salida:** se cambia en la tabla de campos con doble clic o `F2`. **Cambiar campo…** sigue disponible para los campos con número y texto.
- **Qué se va a escribir:** en **Convertir**, una tabla con cada archivo de salida, sus filas, columnas y tamaño estimado, y si ya existe.
- **Resultados:** al elegir un archivo en la lista se ve su resultado, y al revés. **Exportar tabla CSV** se llama **Guardar campos…** y **Abrir carpeta destino**, **Abrir carpeta**.
- **Información técnica:** pasa del menú **Más** a **Explorar**.
- **Rueda del mouse:** desplaza la página y ya no cambia listas desplegables ni pestañas.
- **Buscar actualizaciones** pasa al menú **Ayuda**.
- **Pantallas chicas y teclado:** menos espacio ocupado con poca altura, y el foco siempre visible.
- **Recetas:** guardan las limpiezas. Las anteriores siguen sirviendo; una receta con limpiezas nuevas necesita esta versión.
- **Motor:** módulos `limpieza.py` y `corrector.py`. Sin limpiezas nuevas, los archivos generados son iguales.

## 1.1.1 (se publica con la 1.2.0)

- **Actualizar en redes con filtro web:** la descarga se cortaba si la red tardaba más de 30 segundos en entregar el archivo, como cuando lo revisa antes. Ahora espera hasta 5 minutos, avisa que está esperando y, si se corta, reintenta hasta tres veces.
- **Cancelar la descarga** responde enseguida, aunque la red no conteste.
- **Pantallas chicas:** la ventana entra en una notebook de 1366 × 768 con Windows al 125 % o 150 %. Los botones de abajo quedan siempre a la vista y el resto se desplaza.
- **Consultar:** si se entraba a la pestaña mientras corría otro proceso, la lista de tablas quedaba vacía al terminar.
- **Resultados:** **Abrir carpeta destino**, **Exportar tabla CSV** y el buscador se habilitan solo si el archivo elegido tiene salida o tabla de campos. Tras cancelar, ya no se abre la carpeta del QVD original.
- **Tiempos cortos:** se muestran como `0,3 s` y no como `00:00:00`.
- **Registro:** los botones se deshabilitan cuando no hay nada para copiar, guardar o limpiar.
- **Buscar actualizaciones:** es el nuevo nombre del botón **Actualizar**. Hace lo mismo.
- **Accesibilidad:** los textos de ayuda de los campos tienen más contraste, y las vistas de campos cambian bien al usarlas con un lector de pantalla.

## 1.1.0 (29/12/2026)

- **Gráficos de cada campo:** en **Estadísticas**, el botón **Gráficos…** o un doble clic muestran la distribución de números y fechas, y los 20 valores más frecuentes. Las fechas se agrupan por día, mes o año, según cuánto abarcan. Los valores muy alejados se juntan en una barra aparte para que no aplasten el resto.
- **Reglas de calidad:** la vista **Calidad** indica qué tiene que cumplir cada campo: no está vacío, no se repite, está entre dos valores o en una lista, tiene cierto largo, y otras. Cada regla es un **error** o un **aviso**. **Comprobar** cuenta las filas que no cumplen, con ejemplos.
- **Sugerir reglas:** propone algunas según las estadísticas del archivo.
- **Informe de calidad** en una página HTML, con o sin ejemplos de valores.
- **Fechas relativas:** en una regla, `hoy` es la fecha en que se comprueba.
- **Reglas en las recetas:** se guardan con el resto de la configuración. En la línea de comandos, `--recipe` con `--quality INFORME.html` las comprueba sin convertir y termina con `1` si hay errores.
- **Comparar estadísticas** de dos archivos de la lista: campos que faltan, tipos, nulos, mínimos, máximos y promedios que cambiaron. Se exporta a CSV.
- **Información técnica** (menú **Más**): quién generó el QVD, cuándo, de dónde salieron los datos y cuánto ocupa cada campo.
- **Ventanas:** se quitó de la barra de título el botón «?», que no hacía nada.
- **Estadísticas en HTML:** el archivo exportado incluye el detalle de cada campo.
- **Recetas:** una receta con reglas de calidad necesita esta versión o una posterior. Las demás siguen sirviendo.
- **Motor:** módulos `calidad.py`, `panel_calidad.py`, `graficos.py` y `ventanas_datos.py`. Las conversiones no cambian.

## 1.0.0 (29/12/2026)

- **Consultar:** la pestaña **2. Consultar** ejecuta SQL sobre los QVD de la lista, sin convertirlos. Cada archivo es una tabla. Solo se leen los archivos y los campos que la consulta usa.
- **Resultado de la consulta:** filas numeradas, el tipo de dato de cada columna y orden con un clic en el encabezado (solo de las filas que se ven).
- **Arrastrar campos:** se pueden seleccionar varios en la lista de tablas y arrastrarlos a la consulta; se agregan separados por comas.
- **Tipos y claves:** la lista de tablas muestra el tipo de cada campo y marca las posibles claves primarias (PK) y foráneas (FK), según los nombres y la cantidad de valores distintos.
- **Mismos íconos en toda la aplicación:** Estadísticas, Vista previa y Tabla de campos muestran el tipo de dato con la misma etiqueta. La Vista previa también numera las filas y se ordena con un clic.
- **Pestañas:** la de resultados pasa al tercer lugar y se llama **3. Resultado de la conversión**.
- **Ejemplos:** consultas ya armadas para ver las primeras filas, contar por campo, buscar duplicados, cruzar dos archivos y unir los que tienen los mismos campos.
- **Cruces sugeridos:** según los campos en común; avisa cuando el campo se repite en los dos archivos y el cruce puede multiplicar filas.
- **Exportar el resultado** a Parquet, CSV (también ZIP, GZIP o ZSTD) o DuckDB. También se pueden guardar todos los archivos de la lista en una base DuckDB.
- **Sin acceso a otros archivos:** una consulta solo puede leer los QVD de la lista. No escribe, no se conecta a internet y no carga extensiones.
- **Memoria acotada:** DuckDB usa hasta la cuarta parte de la memoria de la PC, con un máximo de 4 GiB, y sigue en disco si no alcanza. Lo que se guarda en disco se borra al terminar; si el programa se corta, lo borra la próxima consulta.
- **Línea de comandos:** `--query` ejecuta una consulta o un archivo `.sql`, y con `-o` guarda el resultado.
- **Campos con número y texto:** en las consultas aparecen dos veces; `<CAMPO>_NUMERO` es el número.
- **Archivos tomados por un instante:** si otro programa, como un antivirus, retiene la salida al terminar, se reintenta unos segundos antes de dar error.
- **Aviso de versión nueva:** al abrir, la aplicación consulta en segundo plano el número de la última versión y, si hay una nueva, lo avisa junto al nombre. Sin conexión no muestra nada. Se desactiva desde **Ayuda**.
- **Cancelar más rápido:** la preparación de textos muy grandes ya no demora la cancelación, tampoco al convertir.
- **Motor:** módulos `consultas.py` y `panel_consulta.py`. Las conversiones no cambian.

## 0.9.0 (28/12/2026)

- **Recetas:** el menú **Recetas** guarda los archivos incluidos, sus campos, filtros, nombres y limpieza de HTML, y las opciones de salida, en un `.receta.json`. Al abrirla, todo queda igual. El nombre del QVD admite comodines, como `VENTAS_*.qvd`.
- **Control de campos:** si a un QVD le falta un campo que la receta necesita, no se convierte y se avisa cuál. Los campos nuevos también se avisan.
- **Línea de comandos en el portable:** `ConversorQVD-consola.exe` no necesita Python. `--recipe` ejecuta una receta y `--log` guarda lo que pasó. Con **Copiar comando para programarla** se puede usar en el Programador de tareas de Windows.
- **Cambiar campo:** con doble clic, otro nombre en la salida. En los campos que guardan número y texto, permite exportar el texto, el número o los dos (agrega `<CAMPO>_NUMERO`). En la línea de comandos: `--rename` y `--dual`.
- **Copiar campos y filtro** de un archivo a los demás de la lista.
- **Convertir solo si cambió** (`--only-changed`): omite los QVD que no cambiaron desde la última conversión con las mismas opciones.
- **Constancia de conversión** (`--receipt`): `.constancia.json` junto a la salida, con SHA-256 del QVD y de la salida, filas, columnas, filtros y nivel de verificación.
- **Botón Más:** agrupa **Exportar ninguno** y **Limpiar ninguno**.
- **Corregido:** en la línea de comandos, un nombre de campo con caracteres que la consola no puede mostrar interrumpía la conversión.
- **Motor:** módulos `recetas.py`, `constancia.py`, `dialogos.py` y `consola.py`. Sin las opciones nuevas, las salidas no cambian.

## 0.8.0 (28/12/2026)

- **Verificación completa:** la casilla **Verificar todas las filas** (o `--verify-full`) relee la salida y compara todas las filas y todos los campos con el QVD. Sin ella, se compara una muestra, como hasta ahora.
- **Nivel de verificación a la vista:** la tarjeta, el resumen del lote y el registro dicen si se comparó una muestra o todas las filas.
- **Actualizar conserva la versión anterior** en una carpeta al lado, terminada en `.anterior`. Vale para las actualizaciones que se hagan desde esta versión.
- **Portable más liviano:** se quitaron componentes que la aplicación no usa. La compilación controla el peso.
- **Corregido:** al exportar un solo campo a CSV, si tenía nulos, la verificación avisaba diferencias que no existían.
- **Para programar:** el lector de QVD por lotes (`lector.py`) y los escritores de Parquet y CSV (`escritores.py`) quedaron separados del motor. Las salidas son idénticas a las de la 0.7.1.
- **Pruebas en GitHub:** se ejecutan en cada cambio, con las mismas bibliotecas del portable.

## 0.7.1 (28/12/2026)

- **Salida con diferencias:** si la verificación encuentra diferencias con el QVD, la salida se guarda aparte, como `VENTAS.con_diferencias.parquet`. La anterior no se modifica; antes se reemplazaba.
- **Campos con número y texto:** avisa cuando un campo guarda un número y un texto con otro formato, como `1234,5` y `$ 1.234,50`, porque se exporta el texto y el número se pierde. También avisa al inspeccionar.
- **Registro de ejecución:** al copiar o guardar, los valores de los datos salen ocultos (ejemplos, rangos, filtros y diferencias). Se puede destildar **Ocultar valores**.
- **Actualizar:** no instala un ZIP cuya versión no coincide con la anunciada.
- **Pruebas:** crean sus propios QVD con datos inventados y no necesitan ningún archivo.

## 0.7.0 (22/12/2026)

- **Elegir campos:** la tabla de campos suma la columna **Exportar**. Lo que no se exporta no se escribe ni se perfila, así que la conversión tarda menos. Se puede exportar una columna `_LIMPIO` sin su original.
- **Filtrar filas:** vista nueva **Filtrar**, con condiciones numeradas sobre fechas, números y textos (contiene, empieza con, está entre, está en la lista, está vacío, etc.). Se combinan con todas, alguna o una fórmula con Y, O, NO y paréntesis, como `1 Y NO (2 O 3)`. Los textos no distinguen mayúsculas ni acentos, salvo que se tilde **Exacta**.
- **Contar filas:** dice cuántas cumplen antes de convertir; después, la **Vista previa** muestra las primeras. Buscar una palabra en un campo de textos de un archivo de 11 GB tarda alrededor de 20 segundos.
- **Salida parcial:** termina en `_filtrado`, para no reemplazar a la completa. Si ninguna fila cumple, no se crea el archivo y se avisa. La verificación compara cada fila exportada con su fila original.
- **CLI:** opciones `--columns`, `--exclude-columns`, `--filter` y `--filter-combine`.
- **Motor:** módulos `filtros.py` y `panel_filtro.py`. Sin campos excluidos ni filtros, la salida es idéntica a la de la 0.6.0.
- **Guía:** cómo evitar el aviso «Windows protegió su PC».

## 0.6.0 (22/12/2026)

- **Estadísticas por campo:** en la solapa 1, la vista **Estadísticas** calcula con un botón, sobre todas las filas, distintos, nulos y su porcentaje, mínimo, mediana, promedio, máximo, ceros, negativos, primera y última fecha, largo de los textos en caracteres, textos vacíos y valor más frecuente. Avisa si un campo está vacío, tiene un solo valor o puede ser clave. Se puede cancelar.
- **Exportar estadísticas:** a CSV para Excel o a una página HTML autónoma.
- **Vista previa:** las primeras 100 filas, con las columnas `_LIMPIO` marcadas, sin convertir.
- **Tamaño estimado y espacio libre:** debajo de las opciones de salida. La estimación usa una muestra y puede diferir alrededor de un 25 %. Si la salida puede no entrar en el disco, pregunta antes de convertir.
- **Tipos y nulos mucho más rápido al convertir a Parquet:** en un archivo de 11 GB con textos largos, ese paso pasó de 369 a 23 segundos, con el mismo resultado. Los textos libres se descartan con una muestra en lugar de intentar convertir cada valor.
- **Registro de ejecución renovado:** muestra, con fecha y tiempos, los pasos de cada tarea (detección de HTML, estadísticas, revisión del separador, lectura, limpieza, escritura y compresión, verificación, tipos y nulos), con avance en vivo y los errores en rojo. Una línea separa cada corrida. Conserva todo lo ejecutado desde que se abrió la aplicación. Botones **Copiar**, **Copiar detalle técnico**, **Guardar…** y **Limpiar**.
- **Tabla de campos:** la columna **Símbolos** ahora se llama **Distintos**, con una ayuda que la explica.
- **Motor:** módulos `analisis.py` y `registro.py`. El reporte JSON incluye el tiempo de limpieza de HTML (`clean_seconds`).

## 0.5.0 (21/12/2026)

- **Conversión más rápida en PC con varios núcleos:** el programa usa los núcleos que tenga cada PC. Un CSV en ZIP con HTML limpio de 10 GB (9,9 millones de filas) pasó de 17:53 a 6,4 minutos en una PC de 4 núcleos (8 lógicos), con el CSV idéntico byte a byte.
- **ZIP en paralelo:** el CSV se comprime en bloques de 1 MiB, en tantos hilos como núcleos lógicos, con zlib-ng (2,5 veces más rápido que zlib en un solo núcleo). El ZIP es estándar y pesa alrededor de un 2 % más.
- **Limpieza HTML en varios procesos:** desde 4 núcleos lógicos, los textos nuevos de cada lote se limpian en la mitad de los núcleos (hasta 8 procesos). Con menos núcleos, o en archivos chicos, se limpia en el proceso principal como antes.
- **Siempre funciona en un solo núcleo:** si zlib-ng no está disponible se usa zlib; si no se pueden crear procesos, la limpieza sigue en un núcleo y el registro lo avisa.
- **CLI:** opción `--workers N` para limitar los núcleos (`1`: un solo núcleo; `0`, por defecto: todos). El reporte JSON incluye los recursos usados.
- **Resumen de resultados:** las cinco tarjetas (filas, tamaño, verificación, tiempo y campos _LIMPIO) tienen un ícono verde y los textos centrados.
- **Motor:** `ParallelZipStream`, `HtmlCleanPool` y `plan_parallelism`. Nueva dependencia opcional: `zlib-ng`.

## 0.4.0 (21/12/2026)

- **Actualizar:** botón en la barra superior, junto a **Ayuda**, que consulta el último release de GitHub. Si hay una versión nueva, muestra sus novedades y pregunta antes de instalarla. Descarga el ZIP, comprueba el SHA-256 que informa GitHub, cierra la aplicación, reemplaza la carpeta del programa (guía incluida) guardando antes una copia, y la vuelve a abrir. Si algo falla, restaura la versión anterior y lo avisa al reabrirse. La aplicación no se conecta a internet salvo que se apriete el botón.
- **Botones:** **Abrir guía completa** (en la ayuda) y **Usar …** (bajo las opciones CSV) ahora se ven como botones.
- **Motor:** módulo `actualizacion.py`.

## 0.3.1 (21/12/2026)

- **Guía de uso junto al programa:** `Guia_de_uso_ConversorQVD.html` viaja siempre al lado de `ConversorQVD.exe`. `compilar_portable.py` la copia en cada compilación y se detiene si falta.
- **Ayuda (F1):** botón **Abrir guía completa**, visible cuando la guía está junto al programa.

## 0.3.0 (21/12/2026)

- **Revisión del separador CSV:** al elegir CSV, la aplicación revisa en segundo plano si el separador aparece dentro de los textos de los archivos marcados. Muestra en qué columnas y en cuántos textos distintos, sugiere el primer separador que no aparece (o el que menos aparece, si ninguno está libre) con un botón para usarlo, y avisa si hay textos con saltos de línea. La revisión se puede detener y lee solo los valores distintos del QVD.
- **Antes de convertir:** si el separador elegido aparece en los datos, o si la revisión no terminó, pregunta si usar el sugerido, convertir igual o cancelar.
- **Motor:** `scan_csv_delimiters` y `suggest_csv_delimiter`.

## 0.2.2 (21/12/2026)

- **CSV en Excel:** el archivo empieza con la marca UTF-8 (BOM), así que Excel muestra bien tildes y eñes al abrirlo con doble clic. También dentro de ZIP, GZIP y ZSTD.
- **Archivos y Campos:** los encabezados de las dos tablas vuelven a quedar a la par en pantallas donde el campo de filtro es más alto que los botones.

## 0.2.1 (16/12/2026)

- **Archivos y Campos:** los encabezados de las dos tablas quedan en la misma línea, también con la ventana al mínimo o con un filtro sin resultados.
- **Lista de archivos:** muestra cuántos archivos hay y cuántos están incluidos.

## 0.2.0 (16/12/2026)

- **Aspecto:** esquinas redondeadas, botones con tres niveles de importancia, menos negritas y encabezados alineados con sus datos.
- **Resultados:** tipo sugerido separado del detalle, etiquetas 123, ABC, FECHA y S/N, explicación de cada tipo e indicadores más claros.
- **Resumen del lote:** una fila por archivo cuando se procesa más de uno.
- **Flujo:** en Resultados, la barra inferior ofrece volver a la configuración o empezar un nuevo lote. La barra de progreso se ve solo durante un proceso.
- **Estados:** los mismos nombres en toda la aplicación.
- **Opciones recordadas:** carpeta de salida, formato y tamaño de ventana.
- **Ayuda:** el botón Autodetectar HTML explica qué hace y qué genera.

## 0.1.0 (16/12/2026)

Primera versión numerada. El número se define en `__version__`, dentro de `conversor_qvd.py`.

- **Aspecto:** estilo compacto en verde, ícono verde y números con formato argentino.
- **Conversión segura:** pregunta antes de reemplazar salidas, separa archivos con el mismo nombre y conserva la salida anterior si se cancela.
- **Más rápida:** el perfilado evalúa una sola vez cada texto repetido y se puede cancelar.
- **Errores claros:** detecta archivos incompletos al agregarlos, explica el problema y deja el detalle técnico en el registro.
- **Limpieza HTML:** solo se ofrece en campos que pueden ser de texto, avisa si algo no se limpió y Autodetectar suma a lo ya marcado.
- **CSV:** rechaza separadores que generarían un archivo ilegible. La tabla de campos se exporta con `;`.
- **Accesibilidad:** nombres para lectores de pantalla, foco visible y atajos de teclado.
