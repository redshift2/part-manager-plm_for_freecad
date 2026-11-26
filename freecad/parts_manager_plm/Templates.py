"""Parts Manager PLM template browser."""
import os
import FreeCAD
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets
from . import Login
from .TemplatesApi import TemplatesApi

class TemplatesDialog(QtWidgets.QDialog):
    def __init__(self, api, items, parent=None):
        super().__init__(parent)
        self.api = api
        self.items = items
        self.setWindowTitle('PLM Templates')
        self.resize(780, 420)
        layout = QtWidgets.QVBoxLayout(self)
        self.workspace = str(QtCore.QSettings('PMPLM', 'PartsManager').value('workspace', '') or '')
        if self.workspace:
            self.workspace = os.path.abspath(os.path.expanduser(self.workspace))
        layout.addWidget(QtWidgets.QLabel('Active workspace: ' + (self.workspace or 'Not selected')))
        self.table = QtWidgets.QTableWidget(len(items), 3)
        self.table.setHorizontalHeaderLabels(['Template Name', 'Category', 'Description'])
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        for row, item in enumerate(items):
            for col, key in enumerate(('name', 'category', 'description')):
                cell = QtWidgets.QTableWidgetItem(str(item.get(key) or ''))
                cell.setToolTip(cell.text())
                self.table.setItem(row, col, cell)
        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(0, 230)
        layout.addWidget(self.table)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch()
        self.download = QtWidgets.QPushButton('Download')
        self.open = QtWidgets.QPushButton('Open')
        cancel = QtWidgets.QPushButton('Cancel')
        for button in (self.download, self.open, cancel):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.download.clicked.connect(lambda: self.fetch(False))
        self.open.clicked.connect(lambda: self.fetch(True))
        cancel.clicked.connect(self.reject)
        self.table.itemSelectionChanged.connect(self.update_buttons)
        self.update_buttons()

    def update_buttons(self):
        enabled = self.table.currentRow() >= 0 and bool(self.table.selectedItems()) and os.path.isdir(self.workspace)
        self.download.setEnabled(enabled)
        self.open.setEnabled(enabled)

    def fetch(self, open_file):
        item = self.items[self.table.currentRow()]
        try:
            name = item['name']
            target = os.path.join(self.workspace, name)
            if os.path.lexists(target):
                answer = QtWidgets.QMessageBox.question(self, 'Replace template?',
                    'Replace existing file?\n' + target,
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No)
                if answer != QtWidgets.QMessageBox.Yes:
                    return
            if any(os.path.abspath(str(doc.FileName)) == os.path.abspath(target) for doc in FreeCAD.listDocuments().values() if doc.FileName):
                raise RuntimeError('Close the existing FreeCAD document before replacing its file.')
            QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
            try:
                path = self.api.download(item, self.workspace)
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
            if open_file:
                if path.lower().endswith(('.fcstd', '.fcstd1')):
                    FreeCAD.openDocument(path)
                elif path.lower().endswith(('.svg', '.dxf')):
                    import importSVG
                    if path.lower().endswith('.svg'):
                        importSVG.open(path)
                    else:
                        import importDXF
                        importDXF.open(path)
                else:
                    if not QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path)):
                        raise RuntimeError('Downloaded, but could not open: ' + path)
                self.accept()
            else:
                QtWidgets.QMessageBox.information(self, 'Template downloaded', path)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, 'PLM Templates', str(exc))

class TemplatesCommand:
    def GetResources(self):
        return {'Pixmap': os.path.join(os.path.dirname(__file__), 'resources', 'icons', 'templates.svg'),
                'MenuText': 'Templates', 'ToolTip': 'Download or open PLM server templates'}

    def IsActive(self):
        return True

    def Activated(self):
        parent = Gui.getMainWindow()
        try:
            connection = Login.get_connection()
            if not connection.check_connection():
                raise RuntimeError('Log in to the PLM server first.')
            api = TemplatesApi(connection)
            dialog = TemplatesDialog(api, api.list(), parent)
            dialog.exec_()
        except Exception as exc:
            QtWidgets.QMessageBox.warning(parent, 'PLM Templates', str(exc))

def register_command():
    Gui.addCommand('PMPLM_Templates', TemplatesCommand())
