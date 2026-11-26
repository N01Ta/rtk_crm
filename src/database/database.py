import os

from dotenv import load_dotenv

load_dotenv()

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import declarative_base, sessionmaker

# Never hardcode credentials. Set DATABASE_URL in .env for local runs.
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://rtk:rtk_dev_password@localhost:5432/rtk_crm",
)

engine = create_async_engine(DATABASE_URL, echo=False, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
Base = declarative_base()
