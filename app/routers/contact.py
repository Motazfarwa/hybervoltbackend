from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app import schemas
from app.database import get_db
from app.models import ContactRequest

router = APIRouter(prefix="/api/contact", tags=["contact"])


@router.post("", response_model=schemas.ContactOut, status_code=201)
def create_contact(payload: schemas.ContactIn, db: Session = Depends(get_db)):
    c = ContactRequest(**payload.model_dump())
    db.add(c)
    db.commit()
    db.refresh(c)
    return c
