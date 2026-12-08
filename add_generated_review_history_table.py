from database import engine
import models


def main():
    print("Creating generated_review_history table...")
    models.GeneratedReviewHistory.__table__.create(engine, checkfirst=True)
    print("Success!")


if __name__ == "__main__":
    main()
