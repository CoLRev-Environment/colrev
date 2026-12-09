Install CoLRev
==============

This guide installs CoLRev for conducting literature reviews. For developing CoLRev itself, see the :doc:`developer setup guide </dev_docs/setup>`.

Prerequisites
-------------

- Python 3.10–3.13
- Git
- Docker is optional, but recommended for features that use external services.

CoLRev uses Git to version your review project. If you have not configured your Git identity yet, set your name and email:

.. code-block:: bash

   git config --global user.name "Your Name"
   git config --global user.email "you@example.com"

Optional: SSH access to a shared project
----------------------------------------

If your review project is synced with GitHub, GitLab, or another Git hosting service, you can configure SSH key authentication for remote Git operations. This is optional; HTTPS access works too.

Create an SSH key pair and add the public key to your hosting account, following the instructions for your service. For example, see GitHub's `SSH key setup guide <https://docs.github.com/en/authentication/connecting-to-github-with-ssh/generating-a-new-ssh-key-and-adding-it-to-the-ssh-agent>`__ or GitLab's `SSH key documentation <https://docs.gitlab.com/user/ssh/>`__.

Test the connection by replacing ``github.com`` with your Git host, if needed:

.. code-block:: bash

   ssh -T git@github.com

When using SSH, use the SSH remote URL provided by your hosting service (for example, ``git@github.com:USER/REPOSITORY.git``) when connecting to the shared project.

The commands below use a Linux or macOS shell. On Windows, first install WSL2 with Ubuntu using the :doc:`WSL2 setup instructions </dev_docs/setup/windows_wsl2>`, then return here and run the commands inside Ubuntu. You can skip the developer-specific steps on that page.

Install
-------

Create and activate a Python virtual environment, then install CoLRev and its internal packages:

.. code-block:: bash

   python3 -m venv ~/venv-colrev
   source ~/venv-colrev/bin/activate
   python -m pip install --upgrade pip
   python -m pip install colrev
   colrev install all_internal_packages

Activate the virtual environment before using CoLRev in a new terminal session:

.. code-block:: bash

   source ~/venv-colrev/bin/activate

Verify the installation and create a review project:

.. code-block:: bash

   colrev status
   mkdir -p ~/my-review
   cd ~/my-review
   colrev init

The ``colrev init`` command guides you through setting up the project. Use ``colrev status`` in the project directory to see the next steps.
