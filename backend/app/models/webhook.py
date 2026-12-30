from datetime import datetime
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base


class Delivery(Base):
    __tablename__ = "github_deliveries"
    id: Mapped[str] = mapped_column(primary_key=True)
    received_at: Mapped[datetime] = mapped_column(default=datetime.utcnow)
