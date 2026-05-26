from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from pymongo.errors import CollectionInvalid

from app.core.config import settings

_client: AsyncIOMotorClient | None = None

# Các collection chính bám theo mongo.json của dự án.
# MongoDB sẽ tự tạo database khi collection đầu tiên được tạo hoặc ghi dữ liệu.
MONGO_COLLECTIONS: tuple[str, ...] = (
    "classes",
    "subjects",
    "topics",
    "concepts",
    "documents",
    "users",
)

def get_mongo_client() -> AsyncIOMotorClient:
    global _client
    if _client is None:
        _client = AsyncIOMotorClient(settings.MONGO_URI)
    return _client


def get_database() -> AsyncIOMotorDatabase:
    return get_mongo_client()[settings.MONGO_DB]


async def close_mongo_client() -> None:
    global _client
    if _client is not None:
        _client.close()
        _client = None


async def ensure_collections() -> None:
    """Tạo database + collection nếu chưa tồn tại.

    Lưu ý: MongoDB không cần câu lệnh CREATE DATABASE riêng. Database sẽ xuất hiện
    khi có collection hoặc document đầu tiên. Hàm này chủ động tạo collection để khi
    user upload lần đầu thì MongoDB Compass đã thấy đủ collection cần dùng.
    """
    db = get_database()
    existing = set(await db.list_collection_names())

    for collection_name in MONGO_COLLECTIONS:
        if collection_name in existing:
            continue
        try:
            await db.create_collection(collection_name)
        except CollectionInvalid:
            # Trường hợp collection được request khác tạo cùng lúc.
            pass


async def create_indexes() -> None:
    """Tạo index cho các collection chính.

    Hàm này an toàn khi gọi nhiều lần. Nếu collection chưa có, MongoDB cũng tạo được,
    nhưng project vẫn gọi ensure_collections() trước để rõ ràng hơn.
    """
    db = get_database()

    await db.classes.create_index("map_id", unique=True)

    await db.subjects.create_index("map_id", unique=True)
    await db.subjects.create_index("classMapId")
    await db.subjects.create_index([("classMapId", 1), ("name", 1)], unique=True)

    await db.topics.create_index("map_id", unique=True)
    await db.topics.create_index("subjectMapId")
    await db.topics.create_index([("subjectMapId", 1), ("name", 1)], unique=True)

    await db.concepts.create_index("map_id", unique=True)
    await db.concepts.create_index("topicMapId")
    await db.concepts.create_index([("topicMapId", 1), ("name", 1)], unique=True)

    await db.documents.create_index("map_id", unique=True)
    await db.documents.create_index("conceptMapId")
    await db.documents.create_index("typedocs")
    await db.documents.create_index("status")
    await db.documents.create_index("storage.objectKey")

    await db.users.create_index("map_id", unique=True)
    await db.users.create_index("email", unique=True)



async def ensure_database_ready() -> None:
    """Đảm bảo MongoDB đã có database, collection và index.

    Hàm này được gọi ở startup và được gọi lại ngay trước luồng upload để đáp ứng
    yêu cầu: upload lần đầu cũng tự tạo DB + collection nếu trước đó MongoDB rỗng.
    """
    await ensure_collections()
    await create_indexes()
