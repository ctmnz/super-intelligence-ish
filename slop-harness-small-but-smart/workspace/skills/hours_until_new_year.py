from datetime import datetime

now = datetime(2026, 12, 29, 16, 6, 13)
new_year = datetime(2027, 1, 1, 0, 0, 0)
delta = new_year - now
print(f"hours={delta.total_seconds()/3600:.2f}")
print(f"days={delta.days}")
print(f"seconds={delta.total_seconds():.0f}")
