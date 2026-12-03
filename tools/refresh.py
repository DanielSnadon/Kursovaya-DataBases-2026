import psycopg


if __name__ == "__main__":
    with psycopg.connect() as connection:
        connection.execute("SELECT refresh_project_monthly()")
    print("Месячный отчёт обновлён")
