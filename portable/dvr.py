from pathlib import Path

def apply(folder):
    """Expose the existing manual camera form for DVRs without ONVIF."""
    root = Path(folder)/'runtime/_internal/src'
    def patch(name, changes):
        path = root/name
        text = path.read_text(encoding='utf-8')
        for old,new in changes:
            if old not in text:
                raise ValueError(f'Check portable DVR form compatibility in {name}: {old}')
            text = text.replace(old,new,1)
        path.write_text(text,encoding='utf-8')
    patch('console.html',[
        ('<select id="cRole">','<select id="cRole"><option value="belt">Conveyor belt</option>'),
        ('$("cRole").value !== "count"','$("cRole").value === "face"'),
        ('camera ? camera.role : "face"','camera ? camera.role : "belt"')])
    patch('web/app.js',[
        ('<span>Or enter the camera\'s address</span>',
         '<span>Or enter the camera\'s address</span>'),
        ('<input type="text" id="manualHost" placeholder="192.168.0.59"></label></div>',
         '<input type="text" id="manualHost" placeholder="DVR or camera IP"></label></div>'
         '<a href="/classic" target="_blank" rel="noopener">Manual RTSP / DVR channel setup (Settings &gt; Cameras)</a>')])

if __name__ == '__main__':
    apply('dist')
