from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Category

DEFAULT_PERSONAL_CATEGORIES = [
    ("Finance", "Bank statements, invoices, receipts, taxes, investments", True),
    ("Identity", "Passports, national IDs, licenses, certificates, legal papers", True),
    ("Health", "Medical reports, prescriptions, lab results, insurance", True),
    ("Learning", "Books, courses, research papers, study notes", False),
    ("Media", "Personal photos, videos, family archives, creative assets", False),
    ("Home", "Utilities, leases, warranties, vehicle and property records", False),
]


async def seed_default_categories(db: AsyncSession) -> int:
    """Idempotently insert starter Personal categories if they do not exist."""
    created = 0
    for name, description, is_sensitive in DEFAULT_PERSONAL_CATEGORIES:
        existing = await db.scalar(
            select(Category).where(Category.parent_id.is_(None), Category.name == name)
        )
        if not existing:
            db.add(Category(name=name, description=description, is_sensitive=is_sensitive))
            created += 1
    if created:
        await db.commit()
    return created
