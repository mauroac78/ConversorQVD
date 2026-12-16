# Cambios de ConversorQVD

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
