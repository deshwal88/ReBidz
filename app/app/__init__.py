"""ReBidz: Flask application factory."""
import os

from dotenv import load_dotenv
from flask import Flask

from . import db
from .auth import login_manager


def create_app():
    load_dotenv()  # reads DATABASE_URL and SECRET_KEY from .env when running locally
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-only-change-me")
    app.config["DATABASE_URL"] = os.environ["DATABASE_URL"]
    app.config["STORE_NAME"] = "Second Round Thrift"

    db.init_app(app)
    login_manager.init_app(app)

    from .auth import bp as auth_bp
    from .routes.bidder import bp as bidder_bp
    from .routes.staff import bp as staff_bp
    from .routes.owner import bp as owner_bp
    app.register_blueprint(auth_bp)
    app.register_blueprint(bidder_bp)
    app.register_blueprint(staff_bp, url_prefix="/staff")
    app.register_blueprint(owner_bp, url_prefix="/owner")

    from .filters import register_filters
    register_filters(app)

    from flask import render_template
    @app.errorhandler(403)
    @app.errorhandler(404)
    def error_page(e):
        return render_template("error.html", code=e.code, message=e.description), e.code
    return app
