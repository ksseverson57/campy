"""
A stand-in for an Arduino running campy/trigger/trigger.ino, on a pseudo-terminal.

campy opens `FakeArduino().port` as its serialPort. The fake reads commands the
way the sketch does (Arduino's Stream.parseFloat: skip to a digit or '-', read
digits, wait up to 1 s for one more), answers with the sketch's own lines
("Frame rate set to: 20.00 fps."), then waits 4 s (ResetTimer) and throws away
whatever arrived meanwhile. It records what it received and what it did:
  received   (time, bytes) for every read from the port
  commands   (time answered, pins, frame rate) for every command it took
  pulsing    (time, frame rate) each time the trigger started or stopped
answer=False makes a dead board: it reads, but never answers.
reboot() makes it drop everything for a while, as an Uno resetting does when
its port opens, then start over from setup().
"""

import os, threading, time, tty


class FakeArduino:
	def __init__(self, answer=True, timeout_s=1.0, reset_s=4.0):
		self.master, self.slave = os.openpty()
		tty.setraw(self.slave) # no echo: what the fake says must not come back as a command
		self.port = os.ttyname(self.slave)
		self.timeout_s, self.reset_s = timeout_s, reset_s
		self.buf = bytearray()
		self.cond = threading.Condition()
		self.received, self.commands, self.pulsing = [], [], []
		self.rate = 0.0
		self.drop_until = 0.0
		self.restart = self.closed = False
		self.threads = [threading.Thread(target=self._read, daemon=True)]
		if answer:
			self.threads.append(threading.Thread(target=self._run, daemon=True))
		for t in self.threads:
			t.start()

	def close(self):
		# Stop both threads before the master's file descriptor can be reused by
		# another fake: a thread left behind would read or answer on its port
		with self.cond:
			self.closed = True
			self.cond.notify_all()
		os.close(self.slave) # the master then reads end of file
		for t in self.threads:
			t.join(timeout=10)
		os.close(self.master)

	def reboot(self, boot_s=1.5):
		# Like an Uno when its port opens: deaf for boot_s, then setup() again
		with self.cond:
			self.drop_until = time.monotonic() + boot_s
			self.buf.clear()
			self.restart = True
			self.cond.notify_all()

	def said(self):
		return "".join(data.decode() for _, data in self.received)

	# ---- the port

	def _read(self):
		while True:
			try:
				data = os.read(self.master, 1024)
			except OSError:
				return
			if not data or self.closed:
				return
			now = time.monotonic()
			with self.cond:
				self.received.append((now, data))
				if now >= self.drop_until:
					self.buf.extend(data)
					self.cond.notify_all()

	def _print(self, text):
		if self.closed:
			return
		try:
			os.write(self.master, text.encode())
		except OSError:
			pass

	# ---- Arduino's Stream, with its 1 s timeout

	def _peek(self, timeout):
		# timeout None: wait for ever (the sketch's `while (Serial.available() == 0) {}`)
		deadline = None if timeout is None else time.monotonic() + timeout
		with self.cond:
			while not self.buf:
				if self.closed:
					raise _Closed()
				if self.restart:
					raise _Restart()
				left = None if deadline is None else deadline - time.monotonic()
				if left is not None and left <= 0:
					return None
				self.cond.wait(left)
			return chr(self.buf[0])

	def _take(self):
		with self.cond:
			del self.buf[0]

	def _parse_float(self):
		c = self._peek(self.timeout_s)
		while c is not None and not (c.isdigit() or c in "-."):
			self._take()
			c = self._peek(self.timeout_s)
		if c is None:
			return 0.0
		negative, fraction, value, scale = False, False, 0.0, 1.0
		while True:
			if c == "-":
				negative = True
			elif c == ".":
				fraction = True
			else:
				value = value * 10 + int(c)
				if fraction:
					scale *= 0.1
			self._take()
			c = self._peek(self.timeout_s)
			if c is None or not (c.isdigit() or (c == "." and not fraction)):
				break
		value *= scale
		return -value if negative else value

	def _wait_available(self):
		self._peek(None)

	# ---- trigger.ino

	def _command(self):
		self._wait_available()
		n = self._parse_float()
		n = int(n) if n >= 0 else 0
		self._print("\r\nNumber of digital pins: {}\r\nDigital pins: ".format(n))
		pins = []
		for i in range(n):
			self._wait_available()
			pins.append(int(self._parse_float()))
		self._print(",".join(str(p) for p in pins))
		self._wait_available()
		rate = max(0.0, self._parse_float())
		self._print("\r\nFrame rate set to: {:.2f} fps.".format(rate))
		self._print("\r\nFrame period set to: {} microseconds.".format(int(1e6 / int(rate)) if int(rate) else 0xFFFFFFFF))
		self.commands.append((time.monotonic(), pins, rate))
		if self.rate and not rate: # the pins are low from here (SetPinsLow, frame rate 0)
			self.rate = 0.0
			self.pulsing.append((time.monotonic(), 0.0))
		# ResetTimer: wait, then throw away whatever came meanwhile
		with self.cond:
			self.cond.wait_for(lambda: self.closed, self.reset_s)
		with self.cond:
			pending = bool(self.buf)
		while pending:
			self._parse_float()
			with self.cond:
				pending = bool(self.buf)
		if rate != self.rate: # pulses start once ResetTimer is over
			self.rate = rate
			self.pulsing.append((time.monotonic(), rate))

	def _run(self):
		while True:
			try:
				with self.cond:
					self.restart = False
				while time.monotonic() < self.drop_until:
					time.sleep(0.01)
				self._print("Set baudrate to 115200\r\n"
					"Enter comma-separated string in this order: # dig pins, dig pin IDs, frame rate:")
				while True:
					self._command()
			except _Restart:
				self.rate = 0.0
				continue
			except _Closed:
				return


class _Restart(Exception):
	pass


class _Closed(Exception):
	pass
