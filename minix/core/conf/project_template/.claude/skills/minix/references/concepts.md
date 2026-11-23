# minix concepts

Paths are relative to the minix package root (find it with
`python -c "import minix, os; print(os.path.dirname(os.path.dirname(minix.__file__)))"`).
Read the source when a detail matters; this page is the map.

## Entities

- **`SqlEntity`** — `minix/core/entity/sql_entity.py`. SQLAlchemy declarative base.
  Every entity gets `id`, `created_at`, `updated_at`. Default table name is
  `<module>_<snake name>`. A subclass without its own `__tablename__` extends its
  parent's table (single-table inheritance) — the supported way to add columns to a
  built-in table.
  ```python
  class Order(SqlEntity):
      __tablename__ = "orders"
      name: Mapped[str] = mapped_column(String(100))
  ```
- **`PGVectorEntity`** — `minix/core/entity/pgvector_entity.py`. Adds a `vector`
  column; set `vector_size: ClassVar[int]`. Needs the `pgvector` extra.
- **`QdrantEntity`** — `minix/core/entity/qdrant_entity.py`. Pydantic model with
  `id`, `vector`, `payload`; implement `collection()`. Needs the `vdb` extra.
- **`RedisEntity`** — `minix/core/entity/redis_entity.py`. Marker only.

## Repositories

- **`SqlRepository[T]`** — `minix/core/repository/sql/sql_repository.py`.
  `save`, `save_all`, `save_bulk`, `get_all`, `get_by_id`, `get_by(**kw)`, `update`,
  `delete`, `get_session()` for custom queries. Each call commits unless inside
  `sql_transaction`.
  ```python
  class OrderSqlRepository(SqlRepository[Order]):
      def open_for(self, customer_id: int):
          with self.get_session() as s:
              return s.query(self.entity).filter_by(customer_id=customer_id).all()
  ```
- **`PGVectorRepository`** — `minix/core/repository/pgvector/pgvector_repository.py`.
  `search(vector, top_k, max_distance, **filters)`, `search_with_distance`.
- **`QdrantRepository`** — `minix/core/repository/qdrant/qdrant_repository.py`.
  Implement `get_vector_size()`; the collection is created at install.
- **`RedisRepository`** — `minix/core/repository/redis/redis_repository.py`. Holds
  the client; add your own methods.

## Services

- **`SqlService[T]`** — `minix/core/service/sql/sql_service.py`. Receives its
  repository from the module; delegates CRUD. Put business rules here.
- **`PGVectorService`** — `minix/core/service/pgvector/pgvector_service.py`.
- **`QdrantService`** — `minix/core/service/qdrant/qdrant_service.py`.
- **`HelperService`** — `minix/core/service/helper_service.py`. Stateless service
  with no repository; constructed with no arguments; register with
  `add_helper_service`.

## Controllers

- **`Controller`** — `minix/core/controller/controller.py`. Implement
  `get_prefix()` and `define_routes()`; add routes with `self.add_api_route(...)`
  (this is what applies `@protected[...]` role checks). Fetch services inside
  handlers.
  ```python
  class OrderController(Controller):
      def get_prefix(self): return "/orders"
      def list_orders(self): return Registry().get(OrderSqlService).get_all()
      def define_routes(self):
          self.add_api_route("/", self.list_orders, methods=["GET"], tags=["Orders"])
  ```
- Role protection: `protected[UserRole.ADMIN]` on a method,
  `protected_controller[...]` on a class — `minix/core/modules/api_key/dependencies.py`.

## Modules

- **`Module` / `BusinessModule`** — `minix/core/module/module.py`,
  `minix/core/module/business_module/business_module.py`. A module is an
  **instance** built fluently:
  ```python
  OrdersModule = (
      BusinessModule("orders")
      .add_binding(Order, OrderSqlRepository, OrderSqlService)
      .add_controller(OrderController)
      .add_task(ShipOrderTask)
  )
  ```
  `add_binding(entity, repository, service, connection=None, *, provides_repository=None, provides_service=None)` —
  `connection` names a `DATABASES` / `QDRANT_CONNECTIONS` key. `provides*=` and
  `add_controller(..., provides=Base)` register your subclass under a framework
  base class so framework lookups resolve to it.
  Also: `add_helper_service`, `add_task`, `add_periodic_task`, `add_consumer`,
  `add_model(ModelCls, {kwargs})`, `exclude_all_consumers()`,
  `exclude_all_controllers()`. `add_entity` / `add_repository` / `add_service` are
  deprecated.

## Registry

- **`Registry`** — `minix/core/registry/registry.py`. Process-wide singleton DI
  container: `Registry().get(Cls, salt=None)`, `Registry().register(Cls, obj)`.
  `get` returns `None` for a missing key — it does not raise.

## Connectors and transactions

- **`SqlConnector`** — `minix/core/connectors/sql_connector/sql_connector.py`.
  Reads `DATABASES[connection]`; postgresql, mysql, clickhouse.
- **`sql_transaction(connection="default")`** —
  `minix/core/connectors/sql_connector/transaction.py`. One session across
  repositories and modules; nested blocks become savepoints.
  ```python
  with sql_transaction():
      Registry().get(OrderSqlService).save(order)
      Registry().get(InvoiceSqlService).save(invoice)
  ```
- **`sql_lock(name, wait=True, connection="default")`** —
  `minix/core/connectors/sql_connector/lock.py`. A named lock shared by every process
  on the same PostgreSQL or MySQL database; yields whether it was taken. Not
  re-entrant. Long form: `Registry().get(SqlConnector).lock(name)`.
  ```python
  with sql_lock(f"chat-{chat_id}", wait=False) as taken:
      if not taken:
          return  # someone else is on it
  ```
- **`QdrantConnector`** — `minix/core/connectors/qdrant_connector/connector.py`.
- **`RedisConnector`** — `minix/core/connectors/redis_connector/redis_connector.py`.
- **`ObjectStorageConnector`** — `minix/core/object_storage/connector.py` (S3/MinIO,
  async methods). Import it from `minix.core.object_storage`; that is the class
  bootstrap registers.
- Connectors are created from settings maps by bootstrap; do not pass config objects
  (`SqlConnectorConfig(...)`) or `connector_salt=` — both are deprecated.

## Tasks, scheduling, workflows (Celery)

- **`Task` / `PeriodicTask`** — `minix/core/scheduler/task/task.py`. Implement
  `get_name()` and `run(...)`; periodic tasks add `get_schedule()` (a `crontab`).
  Constructor arguments become the run arguments.
  ```python
  Registry().get(Scheduler).run_task(ShipOrderTask(order_id=order.id))
  ```
- **`Scheduler`** — `minix/core/scheduler/scheduler.py`. RedBeat for beat.
- **`Workflow`** — `minix/core/scheduler/workflow.py`. DAG of tasks. `add` returns
  the node id, so call it once per node (it does not chain):
  ```python
  wf = Workflow("ship")
  wf.add(PackTask(order_id=1), node_id="pack")
  wf.add(ShipTask(order_id=1), node_id="ship", depends_on=["pack"])
  Registry().get(Scheduler).run_workflow(wf)
  ```

## Kafka consumers

- **`AsyncConsumer`** — `minix/core/consumer/async_consumer.py`. Implement
  `get_config()` (topics, group id) and `async run(message)`. Runs in the API
  process. There is no producer in minix yet — that is a minix gap.

## ML models

- **`Model` / `EmbeddingModel`** — `minix/core/model/model.py`,
  `minix/core/model/embedding_model.py`. Register with `add_model`.
- **`MlflowModel`** — `minix/core/model/mlflow_model.py` (`ai` extra).

## Settings

- **`settings`** — `minix/core/conf/__init__.py`. Global defaults
  (`minix/core/conf/global_settings.py`) overlaid by the project's `config.py`
  (`Settings(BaseSettings)` + `config = Settings()`).
- **`env(key, default, cast=...)`** — `minix/core/conf/env.py`. Use it **inside
  `config.py`** to read environment variables.
- Reading: framework maps through `settings.DATABASES` etc.; project fields through
  the pydantic instance (`from config import config; config.my_field`). Project fields
  are not copied onto `settings`.
- Settings maps: `DATABASES`, `CELERY_CONNECTIONS`, `REDIS_CONNECTIONS`,
  `KAFKA_CLUSTERS`, `QDRANT_CONNECTIONS`, `OBJECT_STORAGES`, `INSTALLED_MODULES`,
  `MLFLOW_*`, `OIDC_*`.

## Bootstrap

- **`bootstrap_from_settings()`** — `minix/core/bootstrap/bootstrap.py`. Registers
  connectors from settings maps and installs `INSTALLED_MODULES`. `bootstrap()` is
  deprecated. Entry points live in `entries/api.py`, `entries/worker.py`,
  `entries/beat.py`.

## Built-in modules

- **auth** — `minix/core/modules/auth/module.py`. Email + password login: JWT access tokens,
  rotating refresh tokens, `get_current_user` for protected routes. The project owns
  `User(BaseUser, EmailPasswordLogin)` and installs `auth_module(user=User)`; enable with `minix add auth`.
- **api_key** — `minix/core/modules/api_key/module.py`. API keys (`X-API-Key`),
  `UserRole`, `protected`, `protected_controller`, `RequireAdmin`.
- **oidc** — `minix/core/modules/oidc/module.py`. Authorization Code + PKCE login.
- **rag** — `minix/core/modules/rag/module.py`. Ingestion, chunking, hybrid retrieval,
  LiteLLM chat and embeddings (`minix/core/modules/rag/llm_factory.py`). Enable with
  `minix add rag`.

## Sync vs async

SQL, Redis and PGVector repositories and services are synchronous. Qdrant, object
storage and consumers are async. Celery tasks are sync. Controllers may be either.
