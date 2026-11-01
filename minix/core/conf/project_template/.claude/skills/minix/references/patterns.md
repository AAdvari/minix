# minix patterns

## 1. Bindings are triples, kept grouped

`BusinessModule` pairs entities, repositories and services **by position**: service
*i* receives repository *i*, built from entity *i*. Use one `add_binding` per triple
so the order cannot drift:

```python
OrdersModule = (
    BusinessModule("orders")
    .add_binding(Order, OrderSqlRepository, OrderSqlService)
    .add_binding(Invoice, InvoiceSqlRepository, InvoiceSqlService)
)
```

## 2. No repository? Use a helper service

A service that only orchestrates other services or calls an API is a
`HelperService` registered with `add_helper_service`. Never add a dummy entity and
repository just to satisfy the binding count.

## 3. Long-running work: request → pending result → task → poll

1. The controller calls `service.submit(...)`.
2. The service saves a request row and a result row with status `PENDING`
   (inside one `sql_transaction`), then dispatches a task:
   `Registry().get(Scheduler).run_task(ProcessTask(request_id=req.id))`.
3. The task updates the result status (`RUNNING` → `SUCCEEDED`/`FAILED`) and data.
4. `GET /<prefix>/results/{id}` returns the result as a DTO.

Make task handlers idempotent: Celery may run a task more than once.

## 4. Writes that must succeed together

```python
from minix.core.connectors import sql_transaction

with sql_transaction():          # sql_transaction("analytics") for another connection
    orders.save(order)
    invoices.save(invoice)
```

## 5. Cross-module access

A module reaches another module only through that module's **service**, fetched
inside a method: `Registry().get(OtherSqlService)`. Do not import another module's
repository or entity to write to it. Do not merge modules because their entities are
related — put the foreign key on the owning entity.

## 6. Heavy clients are lazy

Never call `Registry().get(...)` or build a client at import time. In tasks and
services, create expensive clients on first use:

```python
def _ensure_ready(self):
    if self._client is None:
        self._client = build_client(config.some_url)  # from config import config
```

## 7. Configuration only through `config.py`

Add a typed field to `Settings` in `config.py` (read the environment there with
`env("KEY", default)` or let pydantic-settings map the field name), then read it from
the pydantic instance:

```python
from config import config

model = config.intake_llm_model
```

`minix.core.conf.settings` carries only the framework's exported names (`APP_NAME`,
`DATABASES`, `QDRANT_CONNECTIONS`, … and uppercase module-level names in `config.py`) —
a project field is **not** on `settings`. No `os.getenv` and no `load_dotenv()` in
application code or entry points — minix loads `.env` itself.

## 8. Tests

- Register fakes before installing a module: `Registry().register(SqlConnector, fake)`,
  `Registry().register(SomeService, stub)`.
- `pytest.importorskip("qdrant_client")` (etc.) for tests that need an extra.
- `settings.configure(DATABASES={...})` to set settings in tests.
- The `Registry` is a process-wide singleton and nothing resets it between tests —
  register every dependency a test relies on in that test's setup.

## 9. Migrations

Schema changes go through `minix db makemigrations -m "…"`, review the revision,
`minix db migrate`, then `minix db check`. Each `DATABASES` connection has its own
`migrations/<connection>/`. Never call `Base.metadata.create_all()`.

## 10. Entry points

`entries/api.py` (`bootstrap_from_settings()`; `Api = Registry().get(FastAPI)`),
`entries/worker.py` and `entries/beat.py` (exclude consumers and controllers, then
bootstrap; expose `Registry().get(Scheduler).get_app()`). Keep them as generated.
