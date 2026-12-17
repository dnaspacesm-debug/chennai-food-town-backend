"""Reset the MongoDB tax invoice counter so the next generated invoice starts at 0."""

from app.database.connection import close_mongo_connection, connect_to_mongo, get_database
from app.services.invoice_pdf_service import reset_invoice_counter


def main() -> None:
    connect_to_mongo()
    try:
        db = get_database()
        next_no = reset_invoice_counter(db)
        print(f"Invoice counter reset successfully. Next generated invoice number: {next_no}")
    finally:
        close_mongo_connection()


if __name__ == "__main__":
    main()
