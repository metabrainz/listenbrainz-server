from flask_login import current_user
from flask_socketio import SocketIO, join_room, emit, disconnect
from werkzeug.exceptions import BadRequest

from listenbrainz.db import playlist as db_playlist
from listenbrainz.webserver import db_conn
from listenbrainz.webserver.views.api_tools import is_valid_uuid
from listenbrainz.websockets.listens_dispatcher import ListensDispatcher

socketio = SocketIO(async_mode="gevent", cors_allowed_origins='*', logger=True, engineio_logger=True)


@socketio.on('json')
def handle_json(data):
    try:
        user = data['user']
    except KeyError:
        raise BadRequest("Missing key 'user'")
    join_room(user)


@socketio.on('change_playlist')
def dispatch_playlist_updates(data):
    identifier = data['identifier']
    idx = identifier.rfind('/')
    playlist_id = identifier[idx + 1:]
    emit('playlist_changed', data, to=playlist_id)


@socketio.on('joined')
def joined(data):
    if not isinstance(data, dict) or 'playlist_id' not in data:
        raise BadRequest("Missing key 'playlist_id'")
    playlist_mbid = data['playlist_id']
    if not is_valid_uuid(playlist_mbid):
        raise BadRequest(f"Invalid playlist_id: {playlist_mbid}")
    if not current_user.is_authenticated:
        disconnect()
        return
    playlist = db_playlist.get_by_mbid(db_conn, playlist_mbid)
    if playlist is not None and playlist.is_modifiable_by(current_user.id):
        join_room(playlist_mbid)
        emit('joined', {'status': 'success'}, to=playlist_mbid)
    else:
        disconnect()


def run_websockets(app, host='0.0.0.0', port=7082, debug=True):
    socketio.init_app(app)
    dispatcher = ListensDispatcher(app, socketio)
    socketio.start_background_task(dispatcher.start)
    socketio.start_background_task(dispatcher.flush_listens_periodically)
    socketio.run(app, debug=debug, host=host, port=port)
