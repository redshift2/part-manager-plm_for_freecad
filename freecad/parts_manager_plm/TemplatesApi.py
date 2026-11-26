"""Read-only template API using the shared authenticated session."""
import os
import tempfile
from pathlib import Path

class TemplatesApi:
    def __init__(self, connection):
        self.connection = connection

    def get(self, action, **kwargs):
        response = self.connection.session.get(
            self.connection.url.rstrip('/') + '/serverAdmin/' + action,
            timeout=(10, 60), allow_redirects=False, **kwargs)
        if response.status_code != 200:
            status = response.status_code
            response.close()
            raise RuntimeError('Template request failed (HTTP {}).'.format(status))
        return response

    def list(self):
        with self.get('templateList', headers={'Accept': 'application/json'}) as response:
            items = response.json()['templates']
        if not isinstance(items, list):
            raise RuntimeError('Invalid template list from server.')
        return items

    def download(self, item, workspace):
        name = item['name']
        if not name or name in ('.', '..') or '/' in name or chr(92) in name or chr(0) in name:
            raise RuntimeError('Invalid template filename.')
        target = Path(workspace) / name
        temporary = None
        try:
            with self.get('downloadTemplate', params={'id': item['id']}, stream=True) as response:
                if response.headers.get('Content-Type', '').split(';')[0].strip() != 'application/octet-stream':
                    raise RuntimeError('Server did not return a template file.')
                with tempfile.NamedTemporaryFile(dir=workspace, prefix='.template-', delete=False) as out:
                    temporary = out.name
                    for chunk in response.iter_content(65536):
                        out.write(chunk)
                if item.get('size') is not None and os.path.getsize(temporary) != int(item['size']):
                    raise RuntimeError('Template size changed or download incomplete. Reopen the template window.')
            os.replace(temporary, target)
            return str(target)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
