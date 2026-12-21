from __future__ import annotations

import streamlit as st

from dashboard.labels_util import load_labels
from db.models import get_db, load_config


@st.cache_resource
def cached_config_labels():
    return load_config(), load_labels()


def init_db():
    config, labels = cached_config_labels()
    return get_db(config, dashboard=True), config, labels
