"""The rules of time attack: a countdown for each question, and the score. No interface code."""
import time

LIMITS = (5, 10, 15, 30) # Seconds per card
CARDS_PER_ROUND = 20

class Round:
    def __init__(self, seconds, total, now=time.monotonic):
        self.seconds, self.total = seconds, total
        self.known = 0          # Answered in time, and not rated Miss
        self.best_run = 0       # The most known in a row
        self._run = 0
        self._answer_times = [] # Only of the cards answered in time
        self._now = now
        self.ask()

    def ask(self):
        """A new question. Its clock only starts at resume()."""
        self._used, self._started = 0, None
        self.in_time = None # Until it's answered

    def resume(self):
        if self._started is None and self.in_time is None: self._started = self._now()

    def pause(self):
        self._used, self._started = self.used, None

    @property
    def is_running(self): return self._started is not None

    @property
    def used(self):
        """Seconds spent on this question."""
        return self._used + (self._now() - self._started if self.is_running else 0)

    @property
    def left(self): return max(0, self.seconds - self.used)

    def answer(self):
        """The answer is shown. Stops the clock, and returns whether that was in time."""
        self.pause()
        self.in_time = self.used < self.seconds
        if self.in_time: self._answer_times.append(self.used)
        return self.in_time

    def rate(self, rating):
        if self.in_time and rating > 1:
            self.known += 1
            self._run += 1
            self.best_run = max(self.best_run, self._run)
        else: self._run = 0

    @property
    def average(self):
        """Seconds per answer, or None if none was in time."""
        return sum(self._answer_times) / len(self._answer_times) if self._answer_times else None
