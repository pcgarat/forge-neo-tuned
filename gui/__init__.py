"""GUI local para forge-neo.

Se sirve desde la biblioteca estándar de Python y se usa desde el navegador, así
que no añade ningún paquete al sistema: basta con python3, que el proyecto ya
necesita para `make up-interactive` y los tests.

`core` es la lógica pura (composición de comandos, lectura de estado,
requisitos, fichero .env) y no sabe nada del servidor; `server` expone esa lógica
por HTTP a una página de una sola vista.
"""
