from src.config.database import Base, engine
from src.models import account, dataset, review, run, switching  # noqa: F401


def bootstrap():
    Base.metadata.create_all(engine)
