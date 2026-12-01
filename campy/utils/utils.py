import signal
import logging
import time
from multiprocessing.connection import wait

class QueueKeyboardInterrupt(object):
	'''
	Usage:
	from campy.utils.utils import HandleKeyboardInterrupt

	with QueueKeyboardInterrupt(queue):
		# stuff here will not be interrupted by SIGINT
		<critical_code()>
	'''
	def __init__(self, object):
		# Insert queue object into keyboard interrupt handler for signaling
		self.queue = object["queue"]
		self.message = object["message"]

	def __enter__(self):
		self.signal_received = False
		self.old_handler = signal.signal(signal.SIGINT, self.handler)
				
	def handler(self, sig, frame):
		self.signal_received = (sig, frame)
		print('SIGINT received. KeyboardInterrupt has been queued.', flush=True)
		self.queue.append(self.message)
	
	def __exit__(self, type, value, traceback):
		pass

class HandleKeyboardInterrupt:
	'''
	Usage:
	from campy.utils.utils import HandleKeyboardInterrupt

	with HandleKeyboardInterrupt() as interrupts:
		# stuff here will not be interrupted by SIGINT
		# interrupts.count is how many times Ctrl-C was pressed
		<critical_code()>
	'''
	def __init__(self):
		self.count = 0
		self.last = None

	def __enter__(self):
		self.signal_received = False
		self.old_handler = signal.signal(signal.SIGINT, self.handler)
		return self
				
	def handler(self, sig, frame):
		self.signal_received = (sig, frame)
		# Two presses within a second count as one
		now = time.monotonic()
		if self.last is not None and now - self.last < 1:
			return
		self.last = now
		self.count += 1
		if self.count == 1:
			print('SIGINT received. KeyboardInterrupt has been handled. Each camera closes its video. '
				'If one hangs, press Ctrl-C again to stop it.', flush=True)
		else:
			print('SIGINT received again. Stopping the cameras that have not closed.', flush=True)
	
	def __exit__(self, type, value, traceback):
		pass

def WaitForCameras(processes, names, errors, interrupts=None, every=0.5, grace=5):
	'''
	Wait for every camera process to end, and return {camera name: why} for each
	camera that did not record to the end.
	A camera whose process fails or dies is named at once, and the others go on.
	errors: a queue (multiprocessing SimpleQueue) on which a camera process puts
		(n_cam, why) before it ends because its camera failed.
	interrupts: HandleKeyboardInterrupt. At the second Ctrl-C, the camera processes
		still running are terminated, and killed if still running after grace seconds.
	'''
	failures = {}
	reasons = {}
	running = list(range(len(processes)))
	stopped = None
	killed = False
	while running:
		# A second Ctrl-C stops the cameras that have not closed (hung in a driver,
		# or waiting for an ffmpeg that does not exit)
		if stopped is None and interrupts is not None and interrupts.count >= 2:
			stopped = time.monotonic()
			for n in running:
				print("Stopping {}, which has not closed.".format(names[n]), flush=True)
				processes[n].terminate()
		elif stopped is not None and not killed and time.monotonic() - stopped > grace:
			killed = True
			for n in running:
				processes[n].kill()

		try:
			wait([processes[n].sentinel for n in running], timeout=every)
		except InterruptedError:
			# On Windows this wait also waits on Python's Ctrl-C event, and gives up
			# once the handler has run. Look again: a second press stops the cameras.
			pass

		ended = [n for n in running if not processes[n].is_alive()]
		# A camera process says why before it ends, so read that after it ended
		while not errors.empty():
			n, why = errors.get()
			reasons[n] = why
		for n in ended:
			running.remove(n)
			code = processes[n].exitcode
			if code == 0:
				continue
			if n in reasons:
				why = reasons[n]
			elif stopped is not None:
				why = "stopped by a second Ctrl-C before it closed"
			else:
				why = "its process ended unexpectedly (exit code {})".format(code)
			failures[names[n]] = why
			print("{} did not record to the end: {}".format(names[n], why), flush=True)
	return failures
