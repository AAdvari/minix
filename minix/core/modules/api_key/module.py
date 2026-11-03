from minix.core.module import BusinessModule
from minix.core.modules.api_key.entities import ApiKeyEntity
from minix.core.modules.api_key.repositories import ApiKeyRepository
from minix.core.modules.api_key.services import ApiKeyService

ApiKeyModule = (
    BusinessModule('api_key')
        .add_binding(ApiKeyEntity, ApiKeyRepository, ApiKeyService)
    )


