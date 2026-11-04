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

Other authentication methods do not require this extra. Development installs
include these dependencies so the real-signature tests can run.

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
   poetry install
