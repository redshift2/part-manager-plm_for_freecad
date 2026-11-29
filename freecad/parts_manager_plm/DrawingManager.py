"""Model-driven TechDraw title blocks."""
import os
import re
import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

FIELDS = ('PartNumber', 'Revision', 'DrawingTitle', 'DrawingSubtitle',
          'Material', 'DesignedBy', 'DrawnDate', 'CheckedBy', 'CheckedDate',
          'ApprovedBy', 'ApprovedDate', 'ContractNumber', 'Units',
          'AdditionalText1', 'AdditionalText2')
DEFAULTS = {'Units': 'MILLIMETERS'}
SERVER_FIELDS = ('Revision', 'Material')


def server_material(item):
    # Missing metadata is distinct from an explicitly unassigned material.
    for key in ('materialName', 'materialLabel', 'material'):
        if key not in item:
            continue
        value = item[key]
        if value is None:
            return ''
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, dict):
            for name in ('name', 'label', 'title'):
                if isinstance(value.get(name), str):
                    return value[name].strip()
    return None


def server_version(model):
    """Resolve the document through the existing workspace metadata endpoint."""
    from . import Login
    path = model.Document.FileName
    if not path:
        return None
    connection = Login.get_connection()
    if not connection.connected:
        raise RuntimeError('Log in to refresh PLM metadata.')
    workspace = str(QtCore.QSettings('PMPLM', 'PartsManager').value('workspace', '') or '')
    relative = os.path.basename(path)
    if workspace and os.path.commonpath([os.path.abspath(workspace), os.path.abspath(path)]) == os.path.abspath(workspace):
        relative = os.path.relpath(path, workspace).replace(os.sep, '/')
    response = connection.session.post(connection.url.rstrip('/') + '/plmJson/workspaceParts',
        json={'parts': [{'name': os.path.basename(path), 'relativePath': relative}]}, timeout=15)
    response.raise_for_status()
    items = [item for item in response.json().get('parts', [])
             if item.get('existsInPlm') and item.get('plmPartId') is not None
             and (item.get('relativePath') or item.get('name')) in (relative, os.path.basename(path))]
    if not items:
        return None
    if len(items) != 1:
        raise RuntimeError('Ambiguous PLM part lookup.')
    item = items[0]
    major, minor = item.get('majorVersion'), item.get('minorVersion')
    version = item.get('cadVersion') or item.get('version') or ''
    match = re.fullmatch(r'(\d+)\.(\d+)', str(version))
    if major is None and match:
        major = match.group(1)
    if minor is None and match:
        minor = match.group(2)
    if not re.fullmatch(r'\d+', str(major)):
        raise RuntimeError('Server did not return a valid CAD major version.')
    return str(major), server_material(item)


def linked_pages(model):
    return [p for p in model.Document.Objects if p.TypeId == 'TechDraw::DrawPage'
            and getattr(p, 'DrawingSource', None) == model]

def refresh_sheets(doc):
    for page in doc.Objects:
        if page.TypeId == 'TechDraw::DrawPage' and getattr(page, 'AutoUpdateTitleBlock', False):
            update_page(page)

ALIASES = {'TITLE': 'DrawingTitle', 'DRAWING_NO': 'PartNumber', 'REV': 'Revision',
           'MASS': 'Weight', 'MATERIAL': 'Material', 'CAD_VERSION': 'CADVersion',
           'STATUS': 'LifecycleState'}


def bind(page, model):
    if 'DrawingSource' not in page.PropertiesList:
        page.addProperty('App::PropertyLink', 'DrawingSource', 'Drawing Information')
    if 'AutoUpdateTitleBlock' not in page.PropertiesList:
        page.addProperty('App::PropertyBool', 'AutoUpdateTitleBlock', 'Drawing Information')
        page.AutoUpdateTitleBlock = True
    page.DrawingSource = model


def update_page(page):
    model = getattr(page, 'DrawingSource', None)
    template = page.Template
    if model is None or template is None:
        return
    old = dict(template.EditableTexts)
    new = dict(old)
    for key in old:
        prop = ALIASES.get(key, key)
        if key == 'SCALE':
            new[key] = '1:{:g}'.format(1 / page.Scale) if 0 < page.Scale < 1 else '{:g}:1'.format(page.Scale)
        elif key == 'SheetNumber':
            pages = linked_pages(model)
            new[key] = '{} OF {}'.format(pages.index(page) + 1, len(pages))
        elif prop in SERVER_FIELDS:
            new[key] = str(getattr(model, 'PLMTitleBlock' + prop, ''))
        elif prop in model.PropertiesList:
            new[key] = str(getattr(model, prop))
    if new != old:
        template.EditableTexts = new


class Observer:
    def __init__(self):
        self.pending = set()
        self.busy = False

    def slotChangedObject(self, obj, prop):
        if self.busy:
            return
        doc = obj.Document
        for page in doc.Objects:
            if page.TypeId == 'TechDraw::DrawPage' and getattr(page, 'AutoUpdateTitleBlock', False):
                if (obj.TypeId == 'TechDraw::DrawPage' and prop == 'DrawingSource') or getattr(page, 'DrawingSource', None) == obj or (page == obj and prop in ('Scale', 'DrawingSource', 'AutoUpdateTitleBlock', 'Template')):
                    self.pending.add((doc.Name, page.Name))
        if self.pending:
            QtCore.QTimer.singleShot(0, self.flush)

    def slotDeletedObject(self, obj):
        if obj.TypeId == 'TechDraw::DrawPage':
            name = obj.Document.Name
            QtCore.QTimer.singleShot(0, lambda: self.refresh_document(name))

    def refresh_document(self, name):
        try:
            refresh_sheets(App.getDocument(name))
        except Exception as exc:
            App.Console.PrintWarning('Drawing Manager: {}\n'.format(exc))

    def flush(self):
        if self.busy:
            return
        pending, self.pending = self.pending, set()
        self.busy = True
        try:
            for docname, name in pending:
                try:
                    page = App.getDocument(docname).getObject(name)
                    if page and getattr(page, 'AutoUpdateTitleBlock', False):
                        update_page(page)
                except Exception as exc:
                    App.Console.PrintWarning('Drawing Manager: {}\n'.format(exc))
        finally:
            self.busy = False


_observer = None


class DrawingDialog(QtWidgets.QDialog):
    def __init__(self, doc):
        super().__init__(Gui.getMainWindow())
        self.doc = doc
        self.setWindowTitle('Drawing Manager')
        self.resize(680, 720)
        layout = QtWidgets.QVBoxLayout(self)
        self.models = QtWidgets.QComboBox()
        for obj in doc.Objects:
            if not obj.TypeId.startswith('TechDraw::') and (obj.TypeId in ('App::Part', 'App::Link', 'Assembly::AssemblyObject') or obj.isDerivedFrom('Part::Feature')):
                self.models.addItem('{} ({})'.format(obj.Label, obj.Name), obj.Name)
        for obj in Gui.Selection.getSelection():
            idx = self.models.findData(obj.Name)
            if idx >= 0:
                self.models.setCurrentIndex(idx)
                break
        layout.addWidget(QtWidgets.QLabel('Source model'))
        layout.addWidget(self.models)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        fields_widget = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(fields_widget)
        self.edits = {}
        for field in FIELDS:
            edit = QtWidgets.QLineEdit()
            self.edits[field] = edit
            import re
            label = re.sub(r'(?<=[a-z])(?=[A-Z0-9])', ' ', field)
            form.addRow(label, edit)
        scroll.setWidget(fields_widget)
        layout.addWidget(scroll, 1)
        layout.addWidget(QtWidgets.QLabel('Scale and sheet number are calculated automatically.'))
        self.pages = QtWidgets.QComboBox()
        layout.addWidget(QtWidgets.QLabel('Existing drawing page'))
        layout.addWidget(self.pages)
        self.auto = QtWidgets.QCheckBox('Automatically update linked title block')
        self.auto.setChecked(True)
        layout.addWidget(self.auto)
        for title, callback in [('Refresh PLM Metadata', self.refresh_revision), ('Save Properties', self.save), ('Link / Update Selected Drawing', self.link),
                                ('Update All Linked Drawings', self.update_all), ('Create Drawing from SVG', self.create_local),
                                ('Create Drawing from PLM Template', self.create_server), ('Close', self.accept)]:
            button = QtWidgets.QPushButton(title)
            button.clicked.connect(lambda checked=False, fn=callback: self.run(fn))
            layout.addWidget(button)
        self.models.currentIndexChanged.connect(self.load_and_refresh)
        self.pages.currentIndexChanged.connect(self.load_auto)
        self.refresh_pages()
        self.load_and_refresh()

    def load_and_refresh(self, *args):
        self.load()
        if self.models.currentData():
            self.run(lambda: self.transaction('Refresh PLM metadata', lambda: (self.sync_revision(), refresh_sheets(self.doc))))

    def run(self, fn):
        try:
            fn()
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, 'Drawing Manager', str(exc))

    def model(self):
        obj = self.doc.getObject(self.models.currentData() or '')
        if obj is None:
            raise RuntimeError('Select a source model first.')
        return obj

    def load(self, *args):
        obj = self.doc.getObject(self.models.currentData() or '')
        for field, edit in self.edits.items():
            value = getattr(obj, field, obj.Label if obj and field == 'DrawingTitle' else DEFAULTS.get(field, '')) if obj else ''
            edit.setText(str(value))
            if field in SERVER_FIELDS:
                edit.setText(str(getattr(obj, 'PLMTitleBlock' + field, '')) if obj else '')
                edit.setReadOnly(True)
                continue
            edit.setReadOnly(bool(obj and field in obj.PropertiesList and obj.getTypeIdOfProperty(field) != 'App::PropertyString'))

    def refresh_pages(self):
        self.pages.clear()
        for page in self.doc.Objects:
            if page.TypeId == 'TechDraw::DrawPage':
                self.pages.addItem(page.Label, page.Name)

    def load_auto(self, *args):
        page = self.doc.getObject(self.pages.currentData() or '')
        self.auto.setChecked(getattr(page, 'AutoUpdateTitleBlock', True))

    def transaction(self, label, fn):
        self.doc.openTransaction(label)
        try:
            fn()
            self.doc.recompute()
            self.doc.commitTransaction()
        except Exception:
            self.doc.abortTransaction()
            raise

    def refresh_revision(self):
        self.transaction('Refresh PLM metadata', lambda: (self.sync_revision(strict=True), refresh_sheets(self.doc)))

    def sync_revision(self, strict=False):
        obj = self.model()
        try:
            values = server_version(obj)
        except Exception as exc:
            if strict:
                raise
            App.Console.PrintWarning('Drawing Manager: PLM metadata not refreshed: {}\n'.format(exc))
            return
        for field, value in zip(SERVER_FIELDS, values or ('', '')):
            if value is None:
                message = 'PLM response does not contain a material name; cached material retained.'
                App.Console.PrintWarning('Drawing Manager: ' + message + '\n')
                if strict:
                    QtWidgets.QMessageBox.warning(self, 'Drawing Manager', message)
                continue
            name = 'PLMTitleBlock' + field
            if name not in obj.PropertiesList:
                obj.addProperty('App::PropertyString', name, 'Drawing Information')
            setattr(obj, name, value)
            obj.setEditorMode(name, 1)
            self.edits[field].setText(value)
            if field == 'Revision' and field in obj.PropertiesList and obj.getTypeIdOfProperty(field) == 'App::PropertyString':
                setattr(obj, field, value)
                obj.setEditorMode(field, 1)

    def save_values(self):
        obj = self.model()
        self.sync_revision()
        for field, edit in self.edits.items():
            if field in SERVER_FIELDS:
                continue
            if field not in obj.PropertiesList:
                obj.addProperty('App::PropertyString', field, 'Drawing Information')
            if not edit.isReadOnly() and str(getattr(obj, field)) != edit.text():
                setattr(obj, field, edit.text())

    def save(self):
        def action():
            self.save_values()
            refresh_sheets(self.doc)
        self.transaction('Save drawing properties', action)

    def link(self):
        page = self.doc.getObject(self.pages.currentData() or '')
        if page is None or page.Template is None:
            raise RuntimeError('Select a drawing with a template.')
        def action():
            self.save_values()
            bind(page, self.model())
            page.AutoUpdateTitleBlock = self.auto.isChecked()
            update_page(page)
            refresh_sheets(self.doc)
        self.transaction('Link drawing title block', action)

    def update_all(self):
        def action():
            self.save_values()
            for page in self.doc.Objects:
                if page.TypeId == 'TechDraw::DrawPage' and getattr(page, 'DrawingSource', None):
                    update_page(page)
            refresh_sheets(self.doc)
        self.transaction('Update drawing title blocks', action)

    def create_local(self):
        workspace = str(QtCore.QSettings('PMPLM', 'PartsManager').value('workspace', '') or '')
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Select TechDraw template', workspace, 'SVG (*.svg)')
        if path:
            self.create(path)

    def create_server(self):
        from . import Login
        from .TemplatesApi import TemplatesApi
        connection = Login.get_connection()
        if not connection.check_connection():
            raise RuntimeError('Log in to the PLM server first.')
        api = TemplatesApi(connection)
        items = [i for i in api.list() if str(i.get('name', '')).lower().endswith('.svg')]
        if not items:
            raise RuntimeError('No SVG templates on the server.')
        labels = ['{} — {} ({})'.format(i['name'], i.get('description') or '', i['id']) for i in items]
        label, ok = QtWidgets.QInputDialog.getItem(self, 'PLM drawing templates', 'Template', labels, 0, False)
        if not ok:
            return
        workspace = str(QtCore.QSettings('PMPLM', 'PartsManager').value('workspace', '') or '')
        if not os.path.isdir(workspace):
            raise RuntimeError('Select an active workspace first.')
        item = items[labels.index(label)]
        if os.path.exists(os.path.join(workspace, item['name'])):
            if QtWidgets.QMessageBox.question(self, 'Replace template?', 'Replace local SVG template?', QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No) != QtWidgets.QMessageBox.Yes:
                return
        self.create(api.download(item, workspace))

    def create(self, path):
        def action():
            self.save_values()
            page = self.doc.addObject('TechDraw::DrawPage', 'Page')
            template = self.doc.addObject('TechDraw::DrawSVGTemplate', 'Template')
            template.Template = path
            page.Template = template
            bind(page, self.model())
            page.AutoUpdateTitleBlock = self.auto.isChecked()
            self.doc.recompute()
            update_page(page)
            refresh_sheets(self.doc)
        self.transaction('Create linked drawing', action)
        self.refresh_pages()
        self.pages.setCurrentIndex(self.pages.count() - 1)


class DrawingCommand:
    def GetResources(self):
        return {'Pixmap': os.path.join(os.path.dirname(__file__), 'resources', 'icons', 'drawing-manager.svg'),
                'MenuText': 'Drawing Manager', 'ToolTip': 'Manage model-driven TechDraw title blocks'}

    def IsActive(self):
        return App.ActiveDocument is not None

    def Activated(self):
        DrawingDialog(App.ActiveDocument).exec_()


def register_command():
    global _observer
    Gui.addCommand('PMPLM_DrawingManager', DrawingCommand())
    if _observer is None:
        _observer = Observer()
        App.addDocumentObserver(_observer)
