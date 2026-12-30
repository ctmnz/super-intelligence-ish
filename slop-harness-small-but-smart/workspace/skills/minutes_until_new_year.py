from datetime import datetime

now = datetime.now()
new_year = datetime(now.year + 1, 1, 1, 0, 0, 0)
delta = new_year - now
print(f"now={now.isoformat()}")
print(f"minutes={delta.total_seconds()/60:.1f}")
print(f"hours={delta.total_seconds()/3600:.2f}")
print(f"seconds={delta.total_seconds():.0f}")
