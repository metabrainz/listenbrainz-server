# listenbrainz-server - Server for the ListenBrainz project.
#
# Copyright (C) 2026 MetaBrainz Foundation Inc.
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301, USA.

from flask import current_app
from markupsafe import Markup
from sqlalchemy.dialects.postgresql import UUID

from listenbrainz.model import db
from listenbrainz.model.utils import generate_username_link
from listenbrainz.webserver.admin import AdminModelView


class ExcessiveListens(db.Model):
    __tablename__ = 'excessive_listens'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    entity_type = db.Column(db.String, nullable=False)
    stats_range = db.Column(db.String, nullable=False)
    entity_key = db.Column(db.String(64), nullable=False)
    entity_name = db.Column(db.Text, nullable=False)
    entity_mbid = db.Column(UUID(as_uuid=True))
    artist_name = db.Column(db.Text)
    release_name = db.Column(db.Text)
    listen_count = db.Column(db.Integer, nullable=False)
    threshold = db.Column(db.Integer, nullable=False, default=500)
    generation = db.Column(db.BigInteger, nullable=False)
    last_updated = db.Column(db.DateTime(timezone=True), nullable=False)

    user = db.relationship('User', foreign_keys=[user_id])


def _format_mbid(view, context, model, name):
    mbid = getattr(model, name)
    if not mbid:
        return Markup("<em>Unmapped</em>")
    entity_type_map = {
        "artists": "artist",
        "recordings": "recording",
        "releases": "release",
        "release_groups": "release-group",
    }
    mb_entity = entity_type_map.get(model.entity_type, "recording")
    return Markup(f'<a href="https://musicbrainz.org/{mb_entity}/{mbid}" target="_blank" rel="noopener">{mbid}</a>')


def _format_user(view, context, model, name):
    if model.user and model.user.musicbrainz_id:
        return generate_username_link(model.user.musicbrainz_id)
    return Markup(f"User {model.user_id}")


class ExcessiveListensAdminView(AdminModelView):
    """Informational admin panel for users exceeding the sitewide listening threshold."""

    can_create = False
    can_edit = False
    can_delete = False

    list_template = 'admin/excessive_listens_list.html'

    column_list = [
        'user.musicbrainz_id',
        'entity_type',
        'stats_range',
        'entity_name',
        'artist_name',
        'release_name',
        'listen_count',
        'threshold',
        'entity_mbid',
        'last_updated',
    ]

    column_labels = {
        'user.musicbrainz_id': 'User',
        'entity_type': 'Entity Type',
        'stats_range': 'Range',
        'entity_name': 'Entity Name',
        'artist_name': 'Artist Name',
        'release_name': 'Release Name',
        'listen_count': 'Listen Count',
        'threshold': 'Threshold',
        'entity_mbid': 'MusicBrainz ID',
        'last_updated': 'Calculation Time',
    }

    column_formatters = {
        'user.musicbrainz_id': _format_user,
        'entity_mbid': _format_mbid,
    }

    column_searchable_list = [
        'user.musicbrainz_id',
        'entity_name',
        'artist_name',
        'release_name',
    ]

    column_filters = [
        'entity_type',
        'stats_range',
        'listen_count',
        'threshold',
        'last_updated',
    ]

    column_default_sort = ('listen_count', True)

    def render(self, template, **kwargs):
        if template == self.list_template:
            try:
                from listenbrainz.db.excessive_listens import get_published_state
                conn = self.session.connection()
                kwargs['publication_states'] = get_published_state(conn)
            except Exception:
                current_app.logger.exception("Failed to load publication states for excessive listens view")
                kwargs['publication_states'] = []
        return super().render(template, **kwargs)
