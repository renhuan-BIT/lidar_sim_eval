from setuptools import find_packages, setup

package_name = 'lidar_data_link_demo'

setup(
    name=package_name,
    version='0.0.0',
    packages=find_packages(exclude=['test']),
    data_files=[
        ('share/ament_index/resource_index/packages',
            ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    maintainer='ubuntu',
    maintainer_email='ubuntu@todo.todo',
    description='TODO: Package description',
    license='TODO: License declaration',
    extras_require={
        'test': [
            'pytest',
        ],
    },
    entry_points={
        'console_scripts': [
            'material_response_checker = lidar_data_link_demo.material_response_check:main',
            'incidence_angle_checker = lidar_data_link_demo.incidence_angle_check:main',
            'light_robustness_check = lidar_data_link_demo.light_robustness_check:main',
            'motion_distortion_deskew_checker = lidar_data_link_demo.motion_distortion_deskew_check:main',
            'angle_accuracy_checker = lidar_data_link_demo.angle_accuracy_check:main',
            'near_blind_zone_checker = lidar_data_link_demo.near_blind_zone_check:main',
            'range_accuracy_checker = lidar_data_link_demo.range_accuracy_check:main',
            'scan_data_link_check = lidar_data_link_demo.scan_data_link_check:main',
        ],
    },
)
