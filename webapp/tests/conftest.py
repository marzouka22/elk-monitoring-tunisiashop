import os

# Le module app.py crée une application réelle à l'import (pour gunicorn) :
# on désactive son test de connectivité pour que les tests restent rapides.
os.environ["STARTUP_CHECK"] = "0"
