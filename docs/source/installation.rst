Installation
============

Requirements
------------

* Python 3.11 or higher
* Installing this package also installs the following dependencies:
  * httpx
  * jwt
  * lxml
  * more-itertools

Installing with pip
-------------------

.. code-block:: bash

   pip install sf-toolkit

For RSA JWT bearer authentication (including encrypted PEM and OpenSSH keys),
install the optional cryptography dependencies:

.. code-block:: bash

   pip install 'sf-toolkit[jwt]'

Other authentication methods do not require this extra. Enable it when running
the development test suite, which includes real RSA signing/decryption tests.
It is not duplicated as an unconditional development dependency: that can make
Poetry's no-re-resolve lock selection install it in main-only deployments.

Installing from source
----------------------

You can install the package from source:

.. code-block:: bash

   git clone https://github.com/AndroxxTraxxon/python-sf-toolkit.git
   cd python-sf-toolkit
   pip install .

Or with Poetry:

.. code-block:: bash

   git clone https://github.com/AndroxxTraxxon/python-sf-toolkit.git
   cd python-sf-toolkit
   poetry install --with dev --extras jwt

For a runtime-only install without the crypto stack, use ``poetry install --only
main``. Add ``--extras jwt`` for JWT support. Regression tests check both lockfile
markers and Poetry's no-re-resolve installation plan; the latter runs when the
Poetry build tool is installed (as it is in public CI).

CI pins Poetry 2.2.1 so the lockfile installation-planning regressions use the
tested installer API rather than an unrelated future internal API change.
