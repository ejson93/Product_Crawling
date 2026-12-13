from __future__ import annotations

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.database import list_schedules
from app.job_runner import job_manager


class WeeklyCrawlScheduler:
    def __init__(self) -> None:
        self.scheduler = AsyncIOScheduler(timezone="Asia/Seoul")
        self._started = False

    def start(self) -> None:
        if not self._started:
            self.scheduler.start()
            self._started = True
        self.sync_schedules()

    def shutdown(self) -> None:
        if self._started:
            self.scheduler.shutdown(wait=False)
            self._started = False

    def sync_schedules(self) -> None:
        if not self._started:
            return
        self.scheduler.remove_all_jobs()
        for sched in list_schedules():
            if not sched["enabled"]:
                continue
            sid = sched["id"]
            trigger = CronTrigger(
                day_of_week=sched["day_of_week"],
                hour=int(sched["hour"]),
                minute=int(sched["minute"]),
                timezone="Asia/Seoul",
            )
            self.scheduler.add_job(
                self._trigger_schedule,
                trigger=trigger,
                id=f"schedule_{sid}",
                kwargs={"sched": sched},
                replace_existing=True,
                misfire_grace_time=3600,
            )

    async def _trigger_schedule(self, sched: dict) -> None:
        mode = sched["mode"]
        job_type = "scheduled_price" if mode == "price_only" else "scheduled_full"
        await job_manager.start_crawl_job(
            manufacturer=sched["manufacturer"],
            category_ids=sched["categories"],
            mode=mode,
            job_type=job_type,
            schedule_id=sched["id"],
        )

    def get_next_runs(self) -> dict[int, str]:
        out: dict[int, str] = {}
        if not self._started:
            return out
        for job in self.scheduler.get_jobs():
            if job.id.startswith("schedule_") and job.next_run_time:
                try:
                    sid = int(job.id.split("_", 1)[1])
                    out[sid] = job.next_run_time.strftime("%Y-%m-%d %H:%M")
                except Exception:
                    pass
        return out


weekly_scheduler = WeeklyCrawlScheduler()
