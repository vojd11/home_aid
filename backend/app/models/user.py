from sqlalchemy import Column, BigInteger, Integer, String, DateTime, Text, func
from sqlalchemy.ext.declarative import declarative_base

Base = declarative_base()


class User(Base):
    __tablename__ = "users"

    id = Column(BigInteger, primary_key=True, index=True)
    email = Column(String, unique=True, index=True, nullable=False)
    password_hash = Column(String, nullable=False)
    locale = Column(String, default="uk-UA")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    last_login = Column(DateTime(timezone=True), nullable=True)
    # Every token carries the version it was issued with and is accepted only
    # while the two match. Signing out adds one, which ends all issued tokens.
    token_version = Column(Integer, nullable=False, default=0, server_default="0")
