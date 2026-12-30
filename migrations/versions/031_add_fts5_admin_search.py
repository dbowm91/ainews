"""Add FTS5 virtual table for admin article search

Revision ID: 031_add_fts5_admin_search
Revises: 030_add_missing_indexes
Create Date: 2026-04-30

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "031_add_fts5_admin_search"
down_revision: Union[str, Sequence[str], None] = "030_add_missing_indexes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # External-content FTS5 table for admin search over original_* fields.
    op.execute("""
        CREATE VIRTUAL TABLE articles_admin_fts USING fts5(
            original_title,
            original_author,
            original_url,
            content='articles',
            content_rowid='id',
            tokenize='porter unicode61'
        )
    """)

    op.execute("""
        INSERT INTO articles_admin_fts(rowid, original_title, original_author, original_url)
        SELECT id, original_title, original_author, original_url FROM articles
    """)

    op.execute("""
        CREATE TRIGGER articles_admin_fts_ai AFTER INSERT ON articles BEGIN
            INSERT INTO articles_admin_fts(rowid, original_title, original_author, original_url)
            VALUES (new.id, new.original_title, new.original_author, new.original_url);
        END
    """)

    op.execute("""
        CREATE TRIGGER articles_admin_fts_au AFTER UPDATE ON articles BEGIN
            INSERT INTO articles_admin_fts(articles_admin_fts, rowid, original_title, original_author, original_url)
            VALUES ('delete', old.id, '', '', '');
            INSERT INTO articles_admin_fts(rowid, original_title, original_author, original_url)
            VALUES (new.id, new.original_title, new.original_author, new.original_url);
        END
    """)

    op.execute("""
        CREATE TRIGGER articles_admin_fts_ad AFTER DELETE ON articles BEGIN
            INSERT INTO articles_admin_fts(articles_admin_fts, rowid, original_title, original_author, original_url)
            VALUES ('delete', old.id, '', '', '');
        END
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS articles_admin_fts_ad")
    op.execute("DROP TRIGGER IF EXISTS articles_admin_fts_au")
    op.execute("DROP TRIGGER IF EXISTS articles_admin_fts_ai")
    op.execute("DROP TABLE IF EXISTS articles_admin_fts")
