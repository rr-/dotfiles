from setuptools import find_packages, setup

setup(
    author="dash",
    author_email="dash@bad.pink",
    name="launcher",
    long_description="xdg-open replacement",
    packages=find_packages(),
    entry_points={"console_scripts": ["xdg-open = launcher.__main__:main"]},
)
