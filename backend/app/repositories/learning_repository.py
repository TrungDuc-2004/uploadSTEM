from app.repositories.base_repository import MongoRepository


class ClassRepository(MongoRepository):
    def __init__(self) -> None:
        super().__init__("classes")


class SubjectRepository(MongoRepository):
    def __init__(self) -> None:
        super().__init__("subjects")


class TopicRepository(MongoRepository):
    def __init__(self) -> None:
        super().__init__("topics")


class ConceptRepository(MongoRepository):
    def __init__(self) -> None:
        super().__init__("concepts")


class DocumentRepository(MongoRepository):
    def __init__(self) -> None:
        super().__init__("documents")


class UserRepository(MongoRepository):
    def __init__(self) -> None:
        super().__init__("users")
