import win32serviceutil
import win32service
import win32event
import servicemanager
import subprocess
import os
import sys

class FlaskService(win32serviceutil.ServiceFramework):
    _svc_name_ = "FlaskDashboard"
    _svc_display_name_ = "Flask Dashboard Service"
    _svc_description_ = "Runs the Flask Dashboard in the background"

    def __init__(self, args):
        win32serviceutil.ServiceFramework.__init__(self, args)
        self.hWaitStop = win32event.CreateEvent(None, 0, 0, None)
        self.process = None

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        if self.process:
            self.process.terminate()
        win32event.SetEvent(self.hWaitStop)

    def SvcDoRun(self):
        servicemanager.LogMsg(servicemanager.EVENTLOG_INFORMATION_TYPE,
                              servicemanager.PYS_SERVICE_STARTED,
                              (self._svc_name_, ''))
        # Run your Flask app
        venv_python = os.path.join(os.getcwd(), ".venv", "Scripts", "python.exe")
        backend_entry = os.path.join(os.getcwd(), "backend", "run.py")
        app_path = backend_entry if os.path.exists(backend_entry) else os.path.join(os.getcwd(), "app.py")
        self.process = subprocess.Popen([venv_python, app_path])
        win32event.WaitForSingleObject(self.hWaitStop, win32event.INFINITE)

if __name__ == '__main__':
    win32serviceutil.HandleCommandLine(FlaskService)