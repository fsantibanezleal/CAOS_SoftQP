# Notebooks, español

Diez lecciones avanzan desde una política escalar hasta la integridad de control, la comparación de motores dispersos y la inicialización de solucionadores. Sus versiones paralelas siguen las mismas rutas en [el árbol inglés](../en/README.md). Cada cuaderno ejecuta los métodos del producto, muestra resultados intermedios y responde una pregunta con números calculados.

## Temas

| Tema | Requisitos | Nivel 3 |
|---|---|---|
| [01-soft-constraint-decisions](01-soft-constraint-decisions/) | Arreglos Python y cálculo elemental | [Métodos equivalentes](01-soft-constraint-decisions/03-matching-published-methods.ipynb) |
| [02-matching-solver-initialization](02-matching-solver-initialization/) | Precios con signo y filas duras y flexibles del primer tema | [Pico compartido con PIQP](02-matching-solver-initialization/03-matching-piqp-backends.ipynb), [Inicialización de OSQP](02-matching-solver-initialization/04-learning-osqp-initialization.ipynb), [Conjuntos activos mediante grafos](02-matching-solver-initialization/05-predicting-daqp-working-sets.ipynb) |

## Notebooks

| Notebook | Nivel | Pregunta |
|---|---|---|
| [01-pricing-a-violation](01-soft-constraint-decisions/01-pricing-a-violation.ipynb) | 1 | ¿Cómo desplazan los precios por lado el óptimo escalar? |
| [02-preserving-control-integrity](01-soft-constraint-decisions/02-preserving-control-integrity.ipynb) | 2 | ¿Puede el control acotado recuperarse de un conflicto blando de estado? |
| [03-matching-published-methods](01-soft-constraint-decisions/03-matching-published-methods.ipynb) | 3 | ¿Qué métodos publicados resuelven cada objetivo equivalente? |
| [04-testing-the-computational-claim](01-soft-constraint-decisions/04-testing-the-computational-claim.ipynb) | 4 | ¿Cómo afectan los precios por lado el cálculo y el resultado pareado registrado? |
| [05-directional-group-peaks](01-soft-constraint-decisions/05-directional-group-peaks.ipynb) | 4 | ¿Cómo conserva un máximo direccional la integridad dura y la covarianza por fila? |
| [01-signed-conic-multipliers](02-matching-solver-initialization/01-signed-conic-multipliers.ipynb) | 1 | ¿Por qué se invierte el precio cuando la batería alcanza el límite opuesto? |
| [02-proximal-dispatch-prices](02-matching-solver-initialization/02-proximal-dispatch-prices.ipynb) | 2 | ¿Cuándo un umbral operativo flexible retiene el despacho en el quiebre? |
| [03-matching-piqp-backends](02-matching-solver-initialization/03-matching-piqp-backends.ipynb) | 3 | ¿Coinciden los motores dispersos cuando dos convertidores pagan una sola alarma? |
| [04-learning-osqp-initialization](02-matching-solver-initialization/04-learning-osqp-initialization.ipynb) | 3 | ¿Reduce una inicialización aprendida las iteraciones de OSQP al cambiar los topes activos? |
| [05-predicting-daqp-working-sets](02-matching-solver-initialization/05-predicting-daqp-working-sets.ipynb) | 3 | ¿Qué predicciones recibe DAQP y cuándo se pueden descartar? |

Consulta el [entorno y flujo de ejecución](../README.md). El primer tema conserva los resultados registrados negativos. El segundo usa ejemplos sintéticos propios y dos ajustes didácticos con fuentes separadas.

Cobertura: [mapa de la herramienta completa](../coverage.json). Cada lección de método incluye sensibilidad y adaptación a datos propios; los ejemplos nuevos se distinguen de los estudios congelados.
