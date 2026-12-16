# Diseño de interfaz de SimpliTV

Esta guía define el diseño objetivo para Administración, el reproductor, Cuenta, el inicio de sesión y el cambio de contraseña, tanto en navegador como en la PWA. Se aplica a componentes nuevos y a los que se adapten en futuras tareas. Las reglas de esta guía describen cómo debe comportarse la interfaz. La sección [Casos de referencia](#casos-de-referencia) documenta las diferencias observadas en la versión revisada.

## Apariencia y colores

**Configuraciones → Apariencia** define la identidad visual de la instalación. La paleta contiene fondo, paneles y acento. El desplegable «Colores del texto» muestra «Automáticos» por defecto. Al elegir «Manuales» aparecen los selectores de texto principal y secundario con sus valores anteriores. Al volver a «Automáticos», ambos selectores se ocultan y conservan sus valores. Una misma combinación debe verse igual en la vista previa, al guardar, al abrir otra pantalla y al recibir la actualización de Apariencia. Un cambio de tema debe conservar la sección activa, el foco, los valores de formularios y el estado del reproductor.

| Rol | Superficie o elemento | Regla |
| --- | --- | --- |
| Fondo de aplicación | Página, área detrás de tarjetas y marco de Cuenta | Usar el fondo configurado. El encabezado general y la navegación pueden apoyarse directamente en él. |
| Superficie de panel | Tarjetas, tablas, formularios en tarjeta, diálogos y menús propios | Usar el color de paneles. Si coincide con el fondo, la separación se obtiene con espaciado y, cuando haga falta para identificar el componente, con un borde visible. |
| Superficie de campo | Input, textarea, select cerrado y caja de búsqueda | Derivar de la superficie contenedora. Usar el color de panel si el campo está sobre el fondo de página. En un panel, puede compartir su relleno cuando el borde delimita el campo. |
| Superficie interactiva | Fila bajo el puntero, botón secundario, opción enfocada y selección | Derivar del fondo real del componente. Para hover neutral, partir de una mezcla del 8 % de un texto legible sobre esa superficie y verificar el resultado. Para selección, partir de un 12 % de acento y acompañar el relleno con una marca visible. |
| Texto principal | Títulos, etiquetas de campo, valores, nombres, acciones e información necesaria para actuar | Resolver el texto principal sobre el fondo real. Incluye el nombre del grupo, los canales permitidos y el valor de un campo. |
| Texto secundario | Descripciones, ayuda, ejemplos de entrada, fechas y metadatos de apoyo | Resolver el texto secundario sobre el fondo real. Si el respaldo iguala ambos tonos, mantener la jerarquía con tamaño, peso y posición. |
| Acento | Acción principal, enlace, pestaña activa, selección, progreso y foco | Usar el acento configurado donde se distinga del fondo. Si el contraste falla, ajustar la variante que se pinta sobre esa superficie o añadir una señal contrastante. |
| Texto sobre relleno de acento | Etiqueta e icono de un botón principal o de una selección sólida | Resolver el color sobre el relleno de ese estado. Si cambia el relleno al pasar el puntero o presionar, volver a verificar el contraste. |
| Borde y foco | Límite de campo, divisor, contorno y estado de teclado | Derivar del fondo adyacente. Un divisor decorativo puede ser tenue. El límite o indicador indispensable para reconocer un control debe seguir siendo visible. |

### Contraste y respaldo

1. Identificar la superficie visible en cada estado. Si el fondo es translúcido, componerlo con lo que hay detrás antes de medir.
2. En modo automático, probar el tono base del rol y usar negro o blanco de respaldo según cuál dé mayor contraste. En modo manual, aplicar los tonos elegidos a los roles de texto principal y secundario en cada superficie. Mostrar junto a los selectores manuales que los tonos elegidos pueden dificultar la lectura.
3. Usar **4,5:1 como mínimo para texto**, incluidos valores de campo, instrucciones, opciones de menú, estados, etiquetas de botones y placeholders informativos. Esta guía usa ese piso también para encabezados. Los colores elegidos en modo manual son la excepción para los dos roles configurables. Exigir **3:1 para las partes visuales necesarias** para identificar controles, límites, estados e indicadores de foco, medidos contra el color adyacente relevante. Para controles deshabilitados, explicar el motivo en una ayuda o estado disponible. [WCAG 2.2, criterios 1.4.3 y 1.4.11](https://www.w3.org/TR/WCAG22/#contrast-minimum)
4. Cuando el acento coincida con el fondo, conservarlo en el relleno donde ayude a mantener la identidad visual y añadir un contorno, subrayado o marca de selección con contraste suficiente. Si se usa como texto pequeño, aplicar una variante que alcance 4,5:1. Con foco visible, usar un contorno de al menos 2 px con separación cuando haya espacio y mantenerlo dentro del área visible. [WCAG 2.2, foco visible y foco sin quedar oculto](https://www.w3.org/TR/WCAG22/#focus-visible)
5. Aplicar los mismos criterios en reposo, hover, pulsación, foco, selección y error. En una fila seleccionada que además recibe hover, conservar la marca de selección. En un campo inválido con foco, deben verse a la vez la indicación de error y la de teclado.

### Estados semánticos

Cada estado usa un conjunto de texto o icono, relleno y borde resuelto para su superficie. En temas claros suele funcionar un texto más oscuro sobre un tinte claro. En temas oscuros suele funcionar un texto más claro sobre un tinte oscuro. Si el color semántico tiene poco contraste, ajustar el tono o usar texto legible y reservar el color para un indicador que lo acompañe. La etiqueta visible comunica el significado incluso en escala de grises. [WCAG 2.2, uso del color](https://www.w3.org/TR/WCAG22/#use-of-color)

| Significado | Tratamiento | Ejemplos |
| --- | --- | --- |
| Éxito o estado operativo | Verde adaptado y texto de estado | «Activo», «Cambios guardados» |
| Peligro o error | Rojo adaptado y texto que indica la acción o el problema | «Eliminar», «Error al cargar» |
| Advertencia | Ámbar adaptado y explicación si hay que actuar | «Poco espacio disponible» |
| Información, identidad o estado neutro | Texto y superficie neutros. El acento puede señalar una acción disponible. | Rol «Admin», «Inactivo», «Sistema actualizado» en reposo |

Un usuario «Inactivo» normal se muestra como estado neutro. Una incidencia, bloqueo o fallo usa el rol que corresponda al motivo. El nombre o rol en el encabezado identifica a la cuenta. Si se muestra «Activo» en la tabla de usuarios, esa etiqueta sí expresa un estado operativo.

## Estructura de pantalla y paneles

- **Administración.** En el encabezado general, situar identidad y nombre del panel al inicio, y actualización del sistema, Ver TV, identidad de sesión y Cerrar sesión al final. Debajo va la navegación de secciones y luego el contenido. La sección tiene un título, una descripción breve si aporta contexto y su acción principal junto al título. Filtros y cambios de vista van en la cabecera del contenido que afectan, antes de la tabla o lista.
- **Paneles y tarjetas.** Usar un panel por grupo de contenido o tarea. Orden interno habitual: título y acciones de ese grupo, explicación breve si hace falta, contenido, y estado o acciones de guardado cerca del área a la que corresponden. Alinear los bordes de paneles hermanos. Dentro de un panel, usar separadores o espacios para las subdivisiones. Reservar un panel anidado para un bloque con controles propios, como un perfil desplegable de procesamiento. Los menús desplegables deben aparecer cerrados por defecto. Usar tarjetas repetidas para métricas equivalentes, con valor principal y etiqueta secundaria.
- **Ritmo y tipografía.** Usar la familia de sistema. Como referencia de implementación, usar pasos de 4, 8, 12, 16, 24 y 32 px. Separar etiqueta y campo con 4–8 px, controles relacionados con 8–12 px y secciones con 24–32 px. Usar relleno de 16 px en móvil y 24 px en paneles amplios. Orientar el título de sección a 24 px, el título de panel a 18–20 px, el cuerpo y los campos a 16 px y las ayudas a 14 px. Mantener el orden semántico de encabezados y probar ampliación.
- **Adaptación.** En escritorio, alinear títulos y acciones por extremos cuando quepan. Al reducir el ancho, permitir que el encabezado y las herramientas salten de línea. En móvil, colocar título y descripción primero, acción principal después y filtros encima del contenido. Las columnas pasan a una columna siguiendo el orden del documento. Evitar el desplazamiento horizontal de página. Una tabla ancha puede desplazarse dentro de su propio contenedor, con indicación visible si hace falta. [WCAG 2.2, orden significativo y redistribución](https://www.w3.org/TR/WCAG22/#reflow)
- **Cuenta, acceso y diálogos.** Cuenta usa el fondo como marco y tarjetas de superficie para Perfil, Preferencias de canales y Apariencia de la app instalada. Acceso y cambio de contraseña usan una tarjeta con título, formulario, estado y acción principal. Un diálogo tiene título visible, cierre identificable y una zona de contenido desplazable si hace falta. Al abrir, llevar el foco al título o al primer control pertinente. En confirmaciones destructivas, empezar en la acción segura. Al cerrar, devolver el foco al control que lo abrió o al destino lógico si aquel desapareció.
- **Reproductor.** Sobre el vídeo, usar una base de contraste suficiente para que el texto y los controles se lean sobre fotogramas claros y oscuros. Medir en el punto más transparente detrás de cada elemento. Una tarjeta de Cuenta abierta sobre el reproductor sigue las reglas de panel. Mantener foco visible y navegación lógica con teclado y mando. El fondo de la interfaz y la imagen del vídeo tienen funciones distintas. La publicación de un tema modifica la presentación sin reconstruir la fuente del reproductor.

| Área | Orden dentro de la sección |
| --- | --- |
| Dashboard & Emisión | En la tarjeta de Emisión, situar el selector junto al título con «Saltar episodio» al final de la cabecera. En ancho estrecho, poner el selector debajo del título y antes de las acciones que dependen del canal. El estado de consulta y «Administrar canal» permanecen cerca de la ficha. La audiencia se actualiza automáticamente en la ficha y en la tercera tarjeta, que muestra solo canales con espectadores. |
| Usuarios y Grupos | Título de sección, descripción si hace falta y acción de creación en la cabecera. Controles que afectan a toda la sección, como «Políticas de cuenta», quedan en esa cabecera. Las acciones sobre una entidad quedan en su fila. |
| Biblioteca Multimedia | Primero el explorador con un encabezado propio, búsqueda y cambio de vista juntos. Las métricas van antes de los resultados. En ancho estrecho, buscar y cambiar de vista quedan encima de la lista. Debajo, la sección de procesamiento sitúa el ajuste de prioridad junto a su encabezado y los paneles de compatibilidad y optimización a continuación. |
| Configuraciones → Apariencia | Título y descripción, campos de identidad y colores, vista previa y acciones de guardado. La restauración de cada campo queda junto al campo y la restauración general junto a las acciones del formulario. En ancho estrecho, la vista previa sigue a los campos y precede a las acciones. |

## Componentes

### Botones, navegación e iconos

| Componente | Uso y estados |
| --- | --- |
| Primario | Acción principal del bloque, como «Crear grupo» o «Guardar apariencia». Usar relleno de acento y texto resuelto sobre él. Una acción principal por bloque de decisión. |
| Secundario o de contorno | Acciones auxiliares como «Editar», «Actualizar», «Analizar MP4» o «Cerrar sesión». Usar superficie neutra o transparente, con etiqueta legible. Hover y pulsación varían sobre la superficie local. |
| Destructivo | Acciones como «Eliminar» que requieren comunicar el daño o la pérdida. Usar el rol peligro con texto explícito. La confirmación identifica el objeto y la consecuencia y ofrece «Cancelar». |
| Navegación y selección | La sección activa lleva texto y una línea o indicador persistente. En el selector «Estructura / Archivos», usar botones agrupados con una sola opción activa y `aria-pressed` sincronizado con el estado visual. Dar al foco y al estado activo indicadores distintos y simultáneos. |

- Emplear textos de acción breves y específicos. Un control momentáneamente indisponible debe conservar su lugar y mostrar una causa útil cuando la persona necesite saber cómo habilitarlo. En acciones asíncronas, indicar el proceso cerca del control y comunicar resultado sin mover el foco innecesariamente.
- Usar iconos monocromáticos herederos de `currentColor` para controles funcionales, como buscar, cerrar, desplegar y eliminar. Los botones de solo icono necesitan nombre accesible y un área de interacción adecuada. En pantallas táctiles, procurar áreas de 44 × 44 px para acciones principales y controles del reproductor, con espacio entre ellas.
- No usar emojis en la interfaz. Reservar los iconos Lucide para acciones, estados o señales de navegación que se reconozcan mejor con un símbolo. Servir el bundle desde estáticos y usar `currentColor` para heredar el color del componente en cada tema. Ocultar los iconos decorativos a la tecnología asistiva y acompañar errores, advertencias y acciones destructivas con texto explícito.

### Campos, selectores y formularios

| Parte | Regla |
| --- | --- |
| Etiqueta | Encima del campo y asociada con `label` cuando corresponda. Usar texto principal del contenedor. Identificar requisitos y unidades cerca de la etiqueta, como «Duración (min)». |
| Ayuda | Usar texto secundario del contenedor y una asociación accesible si explica el formato o una restricción. Colocarla cerca del campo. |
| Valor y cursor | Usar texto principal calculado sobre el relleno del campo. El cursor de edición sigue un tono legible sobre ese relleno. Las unidades junto al campo usan el color del lugar donde se pintan. |
| Placeholder | Ejemplo breve en texto secundario calculado sobre el relleno del campo. Evitar la opacidad implícita del navegador cuando reduzca el contraste. «Buscar en biblioteca» puede acompañar una etiqueta persistente «Buscar biblioteca». |
| Borde y foco | Mantener un límite visible en reposo cuando sea necesario para identificar el campo. Hover modifica el borde o el relleno. El foco añade su propio contorno visible. |
| Error | Mostrar un mensaje específico bajo el control, con el rol de error, `aria-invalid` y asociación accesible al mensaje cuando corresponda. Mantener visible el valor introducido. |
| Solo lectura y deshabilitado | Diferenciar un valor consultable de un control temporalmente indisponible. Usar superficie neutra y comunicar la causa cuando afecte a la tarea. |

Los selectores nativos conservan su semántica, navegación y comportamiento de plataforma. El control cerrado comparte relleno, texto, borde y foco con los demás campos. La flecha toma un color legible sobre ese relleno. El esquema nativo se elige según la luminosidad de la superficie del control. Comprobar el menú abierto, la opción activa, las opciones deshabilitadas y los colores forzados del sistema en cada motor compatible. Algunos navegadores dibujan el menú fuera del documento. Aceptar el tratamiento del sistema cuando sea legible. Una sustitución personalizada requiere comprobar antes teclado, lector de pantalla, mando, foco, desplazamiento y cierre.

### Tablas y listas

- La superficie de la tabla coincide con su panel. Usar cabecera con separación suficiente y encabezados legibles. En el HTML, conservar `table`, `th` y `scope` cuando corresponda. Si hay ordenación, el control anuncia la columna y el sentido con `aria-sort` en el encabezado. Alinear texto al inicio y cantidades comparables al final. Mantener formatos uniformes para fechas, duraciones y tamaños.
- Mostrar con texto principal la entidad y los valores necesarios para la tarea. Usar texto secundario para fechas o notas de apoyo cuando sean realmente secundarias. Mantener **Acciones** como última columna. Permitir que los nombres o listados largos se ajusten a varias líneas. Si la interfaz abrevia un contenido necesario, ofrecer una forma de leerlo también con teclado y toque.
- En reposo, usar divisores sutiles. Hover se deriva de la superficie de fila y mantiene legibles texto, etiquetas y acciones. Un hover de lectura puede ser suave. Reservar el cursor de acción para elementos accionables. Las acciones dentro de una fila conservan su propio foco. Si existe selección, usar además una marca persistente y comunicarla a tecnología asistiva.
- Para carga, vacío, búsqueda sin coincidencias y error, mostrar mensajes distintos dentro del área de resultados. Ante un error recuperable, situar «Reintentar» allí. Las listas de Biblioteca y las tablas comparten estas reglas aunque se presenten con estructuras diferentes.

## Casos de referencia

Las cuatro capturas sirven como evidencia visual. Las causas indicadas aquí proceden de revisar el código actual.

| Caso | Causa observada en el código | Resultado esperado al adaptar |
| --- | --- | --- |
| Grupos de Acceso, hover de una fila | `.admin-table tbody tr:hover` usa `--surface-hover`, fijado en CSS a `#1b1e2a`. | El fondo de la fila cambia levemente a partir de la superficie de la tabla. Nombre, usuarios, canales y botones mantienen contraste. Al retirar el puntero vuelve el estado base. |
| Dashboard & Emisión, selector de canal | La regla global de `select` y sus opciones fuerza modo oscuro y fija colores de relleno y de varios estados. `--select-text-main` y `--select-text-muted` se calculan sobre fondos oscuros fijos. | El selector cerrado coincide con los campos del panel. El menú abierto, la opción seleccionada, el hover, el foco y el estado deshabilitado son legibles en Chromium y Firefox. La misma regla cubre el selector de prioridad de Biblioteca. |
| Encabezado y Gestión de Usuarios | `.user-badge`, `.badge-status` y `.btn-danger` recurren a colores semánticos fijos. El encabezado usa verde para identidad. | La identidad usa un tratamiento neutro. «Activo» y «Eliminar» usan el conjunto de colores semántico que corresponde, legible en sus estados y superficies. La etiqueta indica qué sucede aunque el color se pierda. |
| Biblioteca Multimedia, Estructura / Archivos | `.library-view-toggle .active` usa el mismo `--surface-hover` fijo de la tabla. JavaScript cambia la clase activa según la vista. | La selección se lee sobre un fondo derivado de la superficie local y se distingue con una marca persistente. Al activar cada vista cambian juntos contenido, estado visual y estado accesible. La búsqueda y el selector permanecen asociados al bloque de resultados. |

## Integración y revisión

El tema publicado parte de [appearance.py](app/services/appearance.py). El HTML inicial recibe sus variables mediante [client_assets.py](app/services/client_assets.py). La vista previa y la distribución del cambio en vivo se gestionan desde [appearance-admin.js](app/static/js/appearance-admin.js) y [appearance-live.js](app/static/js/appearance-live.js). Los componentes consumen los roles desde [style.css](app/static/css/style.css). El marcado administrativo y los estados dinámicos se encuentran en [admin.html](app/static/admin.html) y [admin.js](app/static/js/admin.js).

El servicio calcula las variables de texto sobre el fondo de página y sobre la superficie de panel. Si la preferencia está vacía, parte del color de fábrica y lo ajusta si el contraste lo exige. La vista previa proyecta las variables del borrador mediante el mismo cálculo que el tema publicado. El borrador se aplica solo al área de muestra hasta guardar. Los componentes nuevos deben reutilizar las variables compartidas de su superficie.

### Criterios de aceptación para cada adaptación

| Configuración de prueba | Qué debe verse o funcionar |
| --- | --- |
| Tema de fábrica | Todas las jerarquías y estados se reconocen con la paleta habitual. Verificar los cuatro casos de referencia. |
| Paleta clara | Probar fondo `#F4F4F5`, panel `#FFFFFF` y acento `#2563EB`. Revisar en particular filas, selectores, bordes, texto secundario y estados rojo y verde. |
| Paletas mixtas | Probar fondo `#F4F4F5` con panel `#1B1E2A` y después invertir ambos. Verificar texto y foco tanto en el encabezado como dentro de paneles, campos y menús. |
| Colores que coinciden | Fijar fondo, panel y acento en `#F4F4F5`. Comprobar que límites de campo, acción principal, texto, selección y foco se distinguen. Repetir con texto principal y secundario igual al fondo para activar el respaldo. |
| Estados e interacción | Recorrer reposo, hover, pulsación, foco, selección, deshabilitado, carga y error, y las combinaciones de estados que aplique el componente. Medir el contraste de los estilos renderizados, incluidos los fondos compuestos. Probar teclado, toque y colores forzados. |
| Disposición | Revisar escritorio, pantalla de 320 px CSS de ancho y texto ampliado al 200 %. Verificar el orden de lectura y de foco, la posición de acciones, los textos largos y el desplazamiento contenido de tablas. Para controles del reproductor, probar también un navegador de TV con mando. |
| Ciclo de Apariencia | Comparar vista previa, Guardar, segunda pestaña abierta, nueva navegación y restauración. Repetir con un formulario o diálogo abierto y con vídeo en marcha. Confirmar que se conservan foco, valores, posición de desplazamiento y avance del vídeo en los flujos correspondientes. |

Una revisión debe indicar qué pantallas y estados se comprobaron, con qué paletas y en qué navegadores o dispositivos. Registrar por separado cualquier comportamiento de plataforma que quede pendiente de comprobar.
